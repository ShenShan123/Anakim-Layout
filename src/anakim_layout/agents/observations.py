"""Link worker-owned views and simulator samples to named, immutable candidates."""

from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
import time

from anakim_layout import views
from . import connectivity, evidence, interface, jobs, media, policy
from .store import charge, digest, file_hash, lock, read, write


def graph(network, plan):
    groups = {name: [] for name in network.left_out}
    for row in ("lower", "upper"):
        for group in plan["placement"][row]:
            for name in group["members"]:
                groups.setdefault(name, []).append(group["id"])
    return dict(ports=network.ports, external=network.left_out, groups=groups,
                devices=[asdict(part) for part in network.mos + network.passives])


def terminals(network):
    result = defaultdict(list)
    for part in network.mos + network.passives:
        for key in ("dgsb" if hasattr(part, "g") else "ab"):
            result[getattr(part, key)].append(dict(device=part.name, terminal=key))
    return result


def traces(candidate, net):
    """Only expose recorded single-ended voltages for this exact net."""
    result = []
    for key in ("simulation", "refinement"):
        sim = candidate.get(key, {})
        if sim.get("status") not in ("pass", "failed"):
            continue
        for entry in sim.get("traces", []):
            if entry["side"] != "post" or entry["axis"] != "time_s":
                continue
            if sim["evidence"].get(entry["path"]) != entry["sha256"]:
                raise RuntimeError("unverified trace")
            for col, probe in enumerate(entry["probes"], 1):
                if probe.lower() == f"v({net.lower()})":
                    result.append(dict(stage=key, column=col, **entry))
    return result


def frame(root, manifest, c, tech):
    plan, geometry, gds = evidence.load(root, manifest, c)
    physical = c["physical"]
    if physical["status"] == "pass":
        evidence.check_files(root, physical)
        gds = root / physical["directory"] / gds.name
        geometry = read(gds.with_name("result.json"))
    return media.Frame(c["id"], gds, tech, plan, geometry)


def cached(store, manifest, source, count, render):
    """Charge once per actual view. Persist SVG bytes for filesystem-free clients."""
    if count == 0:
        return render()
    key = digest([source, *(file_hash(Path(module.__file__)) for module in (media, views, interface, connectivity))])
    directory = store.root / "media"
    with lock(directory / (key + ".lock")):
        return _render(store, manifest, key, count, render)


def _render(store, manifest, key, count, render):
    path = store.root / "media" / (key + ".json")
    with store.transaction() as state:
        cached_hash = state.get("media", {}).get(key)
    if cached_hash:
        if file_hash(path) != cached_hash:
            raise RuntimeError("changed view cache")
        return read(path)
    start = time.monotonic()
    with store.transaction(dict(op="render", key=key, count=count)) as state:
        charge(manifest, state, *(["media"] * count))
    result = render()
    if len(result["attachments"]) != count:
        raise RuntimeError("unexpected media count")
    write(path, result)
    with store.transaction(dict(op="views", key=key)) as state:
        state["media_seconds"] += time.monotonic() - start
        state["media_bytes"] += sum(len(item["data"].encode()) for item in result["attachments"])
        state.setdefault("media", {})[key] = file_hash(path)
        for item in result["attachments"]:
            state["views"][item["id"]] = key
    return result


def stored_view(store, state, view_id, key):
    if not isinstance(view_id, str) or view_id not in state["views"]:
        raise ValueError("unknown view")
    index = state["views"][view_id]
    path = store.root / "media" / (index + ".json")
    if file_hash(path) != state["media"][index]:
        raise ValueError("stale view")
    item = next(a for a in read(path)["attachments"] if a["id"] == view_id)
    if item.get("candidate") != key:
        raise ValueError("stale view for this candidate")
    return {k: v for k, v in item.items() if k != "data"}


def inspect(store, manifest, c, tech, options):
    if "view" in options:
        options["stored"] = stored_view(store, store.state(), options.pop("view"), c["id"])
    if "marker" in options:
        index = options.pop("marker")
        markers = c["physical"].get("markers", [])
        if type(index) is not int or not 0 <= index < len(markers) or "bounds_nm" not in markers[index]:
            raise ValueError("unknown marker or missing marker bounds")
        options["marker_nm"] = markers[index]["bounds_nm"]
    requested = options.get("views")
    if requested is not None and (not isinstance(requested, list) or len(requested) > 6):
        raise ValueError("expected up to six distinct views")
    count = 1 if requested is None else len(requested)
    source = ["inspect", c["id"], c["physical"]["status"], options]
    result = cached(store, manifest, source, count,
                    lambda: media.inspect(frame(store.root, manifest, c, tech), **options))
    if "net" in result:
        sim = c["simulation"] if c["simulation"].get("extraction") else c.get("extraction", {})
        if sim.get("status") in ("pass", "failed"):
            extraction = sim["extraction"]
            graph_file = extraction["graph"]
            if graph_file not in sim["evidence"]:
                raise RuntimeError("unverified RC graph")
            graph = read(store.root / sim["directory"] / graph_file)
            name = result["net"]["name"]
            if name in extraction["cap_ff"]:
                result["net"]["extracted_cap_ff"] = extraction["cap_ff"][name]
            result["net"]["extraction"] = dict(
                graph_sha256=sim["evidence"][graph_file], probe=graph["probes"].get(name),
                segments=extraction["wire_segments"].get(name), lumped=name in extraction["lumped_nets"],
                coupling_ff={b if a == name else a: ff for a, b, ff in graph["coupling_ff"] if name in (a, b)})
    return result


def comparison(store, manifest, parent, child, tech, *, images=True, branch=False, waveform=None, **camera):
    for c in (parent, child):
        evidence.validate(store.root, manifest, c)
    if type(images) is not bool or type(branch) is not bool:
        raise ValueError("expected boolean image and branch settings")
    a, b = [policy.scores(c, manifest) for c in (parent, child)]
    result = dict(parent=parent["id"], candidate=child["id"], attachments=[],
                  delta={k: b[k] - a[k] for k in sorted(a.keys() & b.keys())}, incomparable=[])
    if not all(c["physical"]["status"] == "pass" for c in (parent, child)):
        result["incomparable"].append("physical verification incomplete or failed")
    if manifest["electrical"]:
        for field in ("simulation", "refinement"):
            sims = [c.get(field, {}) for c in (parent, child)]
            if field == "refinement" and not any(sims):
                continue
            result[field] = [{k: s.get(k) for k in ("status", "worst", "worst_corners", "margins")} for s in sims]
            for corner in manifest["corners"]:
                rows = [s.get("measurements", {}).get(corner, {}) for s in sims]
                if (not rows[0] or not rows[1] or rows[0]["condition_id"] != rows[1]["condition_id"]
                        or bool(rows[0].get("refined")) != bool(rows[1].get("refined"))
                        or bool(rows[0].get("seeded_dc")) != bool(rows[1].get("seeded_dc"))
                        or any(not r.get("reproduced") or r["pre_functionality"] != "functional" for r in rows)
                        or sims[0]["extraction"]["lumped_nets"] != sims[1]["extraction"]["lumped_nets"]):
                    result["incomparable"].append(f"{field}/{corner}")
        if result["incomparable"]:
            result["delta"] = {k: v for k, v in result["delta"].items() if k in policy.GEOMETRY}
    keys = [parent["id"], child["id"]]
    frames = [frame(store.root, manifest, c, tech) for c in (parent, child)]
    result["movement"] = interface.compare(*(interface.measure(media.Scene(f)) for f in frames))
    if images:
        def aligned():
            return media.compare(*frames, **camera)
        result.update(cached(store, manifest, ["compare", keys, camera], 3, aligned))
    if branch:
        state = store.state()
        chain = [child]
        while chain[-1]["id"] != parent["id"]:
            if not chain[-1]["parent"]:
                raise ValueError("parent is outside this branch")
            chain.append(jobs.candidate(state, chain[-1]["parent"]))
        chain.reverse()

        def video():
            return media.branch([frame(store.root, manifest, c, tech) for c in chain],
                                [c["action"] for c in chain], **camera)
        clip = cached(store, manifest, ["branch", keys, camera], 1, video)
        result["frames"] = clip["frames"]
        result["attachments"].extend(clip["attachments"])
    if waveform is not None:
        policy.fields(waveform, ("corner", "probe", "window_ns", "refine"), ("corner",))
        corner = waveform["corner"]
        refine = waveform.get("refine", False)
        if type(refine) is not bool or corner not in manifest["corners"] or result["incomparable"]:
            raise ValueError("incomparable traces or unexpected corner")
        directories = []
        for c in (parent, child):
            sim = c.get("refinement" if refine else "simulation", {})
            if corner not in sim.get("measurements", {}):
                raise ValueError("missing trace")
            d = manifest["design"]
            directories.append(store.root / sim["directory"] / d["pdk"] / d["topology"] / corner)
        hashes = [digest(c["refinement" if refine else "simulation"]["evidence"]) for c in (parent, child)]
        plot = cached(store, manifest, ["waveform", keys, hashes, waveform], 1, lambda: media.waveform(
            *directories, probe=waveform.get("probe"), window_ns=waveform.get("window_ns")))
        result["attachments"].extend(plot.pop("attachments"))
        result["waveform"] = plot
    return result
