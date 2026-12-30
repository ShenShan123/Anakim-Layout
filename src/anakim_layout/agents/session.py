"""Version 1 of the layout worker protocol. Only the operator chooses a root."""

from dataclasses import asdict
import json
from pathlib import Path
import re
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time

from anakim_layout import actions, build, circuit, placement, plans, views
from anakim_layout.tech import TECHS
from . import evidence, interface, jobs, observations, policy, regions
from .store import Store, charge, digest, encode, file_hash, read, remaining

VERSION = 1
CAMERA = ("layers", "viewport_nm", "width_px")
FIELDS = {
    "start": ("topology", "pdk", "design_id", "constraints", "objective", "corners", "limits",
              "electrical", "budget", "views"),
    "inspect": ("candidate", "job", "history", "point_nm", "net", "group", "pixel", "view", "marker", "region",
                "views", "connectivity", *CAMERA),
    "propose": ("parent", "trials", "hypothesis", "view", "preview"),
    "evaluate": ("candidate", "stage", "refine", "defer"),
    "run": ("job",),
    "cancel": ("job",),
    "compare": ("parent", "candidate", "images", "branch", "waveform", *CAMERA),
    "promote": ("candidate", "incumbent", "defer"),
    "search": ("method", "seed", "parent", "guide", "trials", "checks", "simulations", "promote"),
}


def _changed(before, after):
    def path(plan, name):
        route = plan["routing"]
        return (route["trunks_nm"].get(name), route["ports_nm"].get(name), route["pins_nm"].get(name),
                route.get("detail", {}).get(name),
                route["height_nm"] if any(p[0] for p in route["pins_nm"].get(name, [])) else None)

    return sorted(n for n in before["routing"]["trunks_nm"] if path(before, n) != path(after, n))


def _brief(c, manifest):
    return dict(candidate=c["id"], parent=c["parent"], action=c["action"], metrics=policy.scores(c, manifest),
                physical=c["physical"]["status"], simulation=c["simulation"]["status"],
                violations=c["violations"], qualified=policy.qualified(c, manifest))


def _boolean(value):
    if type(value) is not bool:
        raise ValueError("expected boolean")
    return value


def _trials(trials):
    if not isinstance(trials, list) or not 1 <= len(trials) <= 128:
        raise ValueError("expected 1 to 128 independent actions")
    result = []
    for action in trials:
        if isinstance(action, dict) and "range" in action:
            key = {"shift_upper": "slots", "widen_trunk": "multiple"}.get(action.get("action"))
            span = action["range"]
            if (not key or key in action or not isinstance(span, list) or len(span) != 2
                    or any(type(n) is not int for n in span) or not 0 <= span[1] - span[0] <= 16):
                raise ValueError("invalid inclusive trial range")
            base = {k: v for k, v in action.items() if k != "range"}
            result.extend({**base, key: n} for n in range(span[0], span[1]+1))
        else:
            result.append(action)
    if len(result) > 128:
        raise ValueError("too many expanded actions")
    return result


class Session:
    def __init__(self, root):
        self.store = Store(root)
        self.root = self.store.root

    @property
    def manifest(self):
        return read(self.store.manifest)

    @property
    def design(self):
        return circuit.Design(**self.manifest["design"])

    @property
    def tech(self):
        return TECHS[self.design.pdk]

    def network(self):
        d = self.design
        return circuit.load(d.topology, d.pdk, d.sizes)

    def request(self, message):
        """Accept JSON values only. A rejection cannot override evidence or the best ID."""
        op = message.get("op") if isinstance(message, dict) else None
        try:
            if not isinstance(op, str):
                op = None
            if op not in FIELDS:
                raise ValueError("unknown operation")
            policy.fields(message, (*FIELDS[op], "op", "version"))
            version = message.get("version", VERSION)
            if type(version) is not int or version != VERSION:
                raise ValueError("unsupported protocol version")
            options = {k: v for k, v in message.items() if k not in ("op", "version")}
            options = json.loads(encode(options))
            if op != "start":
                self.store.state()
            if op == "search":
                from .search import search
                result = search(self, **options)
            else:
                result = getattr(self, op)(**options)
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            result = dict(status="rejected", stage=op, error=str(error), **getattr(error, "details", {}))
        except (OSError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as error:
            result = dict(status="inconclusive", stage=op, error=str(error))
        if self.store.db.exists():
            try:
                state = self.store.state()
                result.update(best=state["best"], fallback=state["fallback"], remaining=remaining(self.manifest, state))
            except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
                result = dict(status="inconclusive", stage="manifest", error=str(error))
        return dict(version=VERSION, op=op, units=dict(length="nm", area="um2", time="s"), **result)

    def start(self, topology, pdk, design_id=None, views=None, *, legacy=None, **request):
        """Resolve the release once. The optional legacy path is operator-only."""
        started = time.time()
        settings = policy.parse(request)
        if (not isinstance(topology, str) or not isinstance(pdk, str) or pdk not in TECHS
                or (topology, pdk) not in circuit.release_cells()):
            raise ValueError("expected a released topology and process")
        if design_id is not None and (not isinstance(design_id, str) or not re.fullmatch("[0-9a-f]{64}", design_id)):
            raise ValueError("invalid design ID")
        if views not in (None, [], ["overview"]):
            raise ValueError("start supports an overview or no media")
        if self.root.exists() and any(self.root.iterdir()):
            raise ValueError("start requires a fresh session directory")
        design, = build.select(circuit.topologies()[topology], {topology}, {pdk}, design_id)
        tech = TECHS[pdk]
        network = circuit.load(topology, pdk, design.sizes)
        constraints = settings["constraints"]
        interface.validate(constraints, network, tech)
        sides = constraints["port_sides"]
        if unknown := sides.keys() - set(network.ports):
            raise ValueError(f"unknown ports {sorted(unknown)}")
        anchor = constraints.get("lock_baseline", "short")
        specs = {}
        for name in ("compact", "short"):
            if sides or (name == anchor and constraints.get("locked_groups")):
                spec = plans.recipe(network, placement.select_plan(network, tech, short_wires=name == "short"))
                if sides:
                    spec["port_sides"] = sides
                if name == anchor:
                    ids = {g["id"] for g in spec["lower"] + spec["upper"]}
                    if unknown := set(constraints.get("locked_groups", [])) - ids:
                        raise ValueError(f"unknown baseline groups {sorted(unknown)}")
                specs[name] = spec
        pins = evidence.pins(design, settings)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "candidates").mkdir()
        controls = evidence.negative_controls(self.root, pins, tech)
        candidates, baselines = {}, {}
        for name in ("compact", "short"):
            short = name == "short"
            with TemporaryDirectory(dir=self.root / "candidates") as tmp:
                c, plan = evidence.preview(Path(tmp), design, short, spec=specs.get(name), action={"action": name},
                                           parent=baselines.get("compact"))
                if c["id"] not in candidates:
                    Path(tmp).rename(self.root / "candidates" / c["id"])
            if not short:
                manifest = dict(version=VERSION, design=asdict(design), inputs=plan["inputs"],
                                compact_area_um2=c["metrics"]["area_um2"], controls=controls, pins=pins,
                                started=started, deadline=started + settings["budget"]["seconds"], **settings)
            baselines[name] = c["id"]
            candidates.setdefault(c["id"], c)
        order = list(candidates)
        if constraints.keys() & set(interface.FIELDS):
            key = baselines[anchor]
            plan, geometry, path = evidence.load(self.root, manifest, candidates[key])
            baseline = interface.measure(evidence.scene(path.parent, manifest, plan, geometry))
            manifest["locks"] = interface.bind(constraints, baseline, key)
            order.sort(key=lambda k: k != key)
        for c in candidates.values():
            plan, _, path = evidence.load(self.root, manifest, c)
            c["violations"] = evidence.screen(manifest, path.parent, plan, c)
        if legacy is not None:
            path = Path(legacy)
            record = read(path)
            gds = path.with_name(topology + ".gds")
            if any(record.get(k) != asdict(design)[k] for k in ("design_id", "pdk", "topology", "sizes")):
                raise ValueError("legacy inputs differ from resolved design")
            key = file_hash(gds)
            if key != record["gds_sha256"]:
                raise ValueError("changed legacy GDS")
            manifest["legacy"] = dict(gds_sha256=key, read_only=key not in candidates)
            if key not in candidates:
                (self.root / "legacy.gds").write_bytes(gds.read_bytes())
        self.store.initialize(manifest, candidates, baselines)
        checks = []
        for key in order:
            job = jobs.schedule(self.store, manifest, key, baseline=True)
            checks.append(jobs.run(self.store, manifest, job["job"]))
            if "locks" in manifest and not self.store.state()["fallback"]:
                break
        state = self.store.state()
        status = "failed" if all(j["status"] in ("pass", "failed") for j in checks) else "inconclusive"
        if state["best"]:
            status = "pass"
        result = dict(status=status, stage="baseline", baselines=baselines, jobs=checks, inputs=manifest["inputs"],
                      candidates=[_brief(c, manifest) for c in state["candidates"].values()])
        if "locks" in manifest:
            result["locks"] = manifest["locks"]
        if manifest.get("legacy"):
            result["legacy"] = manifest["legacy"]
        if state["fallback"]:
            key = state["best"] or state["fallback"]
            info = self.inspect(key, views=views if settings["budget"]["media"] else [])
            result.update({k: v for k, v in info.items() if k != "status"})
        return result

    def inspect(self, candidate=None, job=None, history=False, **options):
        state, manifest = self.store.state(), self.manifest
        if job is not None:
            if candidate or options or history:
                raise ValueError("job polling accepts only a job ID")
            return jobs.find(state, job)
        if candidate is None:
            if options:
                raise ValueError("inspection target required")
            for key in {state["best"], state["fallback"]} - {None}:
                evidence.validate(self.root, manifest, state["candidates"][key])
            result = dict(status="ok", baselines=state["baselines"], jobs=state["jobs"],
                          candidates=[_brief(c, manifest) for c in state["candidates"].values()],
                          media_seconds=state["media_seconds"], media_bytes=state["media_bytes"],
                          objective=manifest["objective"], constraints=manifest["constraints"])
            if "locks" in manifest:
                result["locks"] = manifest["locks"]
            if _boolean(history):
                result["history"] = self.store.history()
            return result
        if candidate == "legacy" and manifest.get("legacy", {}).get("read_only"):
            policy.fields(options, CAMERA)
            path = self.root / "legacy.gds"
            if file_hash(path) != manifest["legacy"]["gds_sha256"]:
                raise RuntimeError("stale legacy GDS")
            with self.store.transaction(dict(op="legacy")) as s:
                charge(manifest, s, "media")
            view = views.render(path, self.tech, candidate="legacy", **options)
            return dict(status="read_only", attachments=[dict(view.metadata, kind="crop", data=view.svg,
                                                              mime="image/svg+xml")])
        c = jobs.candidate(state, candidate)
        evidence.validate(self.root, manifest, c)
        plan, _, _ = evidence.load(self.root, manifest, c)
        network = self.network()
        menu = self.menu(plan["placement"], network)
        if history:
            raise ValueError("use session inspection for history")
        region = options.pop("region", None)
        if region is not None:
            info = regions.describe(network, self.tech, plan["placement"], region, manifest["constraints"])
            if "action" in info:
                menu.append(info["action"])
        observation = observations.inspect(self.store, manifest, c, self.tech, options)
        if region is not None:
            observation["region"] = info
        if "net" in observation:
            name = observation["net"]["name"]
            observation["net"]["terminals"] = observations.terminals(network).get(name, [])
            observation["net"]["traces"] = observations.traces(c, name)
        return dict(status="ok", candidate=candidate, record=c, recipe=plan["placement"],
                    graph=observations.graph(network, plan), actions=menu, **observation)

    def menu(self, spec, network=None):
        manifest = self.manifest
        constraints = manifest["constraints"]
        if spec["array"] and not constraints["array_edits"]:
            return []

        def conflict(action, changes):
            return interface.conflict(manifest, spec, action, changes)

        fixed = constraints["port_sides"].keys() | manifest.get("locks", {}).get("ports", {}).keys()
        edits = actions.menu(network or self.network(), self.tech, spec, conflict=conflict)
        return regions.menu(spec, constraints) + [
            a for a in edits if not (a["action"] == "set_port_side" and a["net"] in fixed)]

    def propose(self, parent, trials, hypothesis="", view=None, preview=0):
        state, manifest = self.store.state(), self.manifest
        c = jobs.candidate(state, parent)
        if not isinstance(hypothesis, str) or len(hypothesis) > 4096:
            raise ValueError("invalid hypothesis")
        if type(preview) is not int or not 0 <= preview <= 16:
            raise ValueError("expected 0 to 16 preview images")
        if view is not None:
            observations.stored_view(self.store, state, view, parent)
        if preview > remaining(manifest, state)["media"]:
            raise ValueError("insufficient media budget for requested previews")
        plan, _, _ = evidence.load(self.root, manifest, c)
        if plan["placement"]["array"] and not manifest["constraints"]["array_edits"]:
            raise ValueError("array editing disabled in this session")
        evidence.check_pins(manifest)
        network = self.network()
        results = []
        for trial in _trials(trials):
            context = dict(op="trial", parent=parent, hypothesis=hypothesis, view=view, action=trial)
            try:
                if isinstance(trial, dict) and trial.get("action") in ("route_local", "route_stage", "reinforce_supplies"):
                    spec = regions.apply(network, plan["placement"], trial, manifest)
                else:
                    spec = actions.apply(network, self.tech, plan["placement"], trial)
                if error := interface.conflict(manifest, plan["placement"], trial, spec):
                    raise error
                for net, side in manifest["constraints"]["port_sides"].items():
                    if spec.get("port_sides", {}).get(net) != side:
                        raise actions.ActionError("locked port side", target=net, expected=side)
                result = self._trial(c, plan, spec, context, manifest)
            except (ValueError, TypeError, KeyError) as error:
                result = dict(status="rejected", stage="action", error=str(error), **getattr(error, "details", {}))
            except (OSError, RuntimeError) as error:
                result = dict(status="inconclusive", stage="route", error=str(error))
            self.store.append(context | result)
            results.append(dict(action=trial, **result))
        accepted = [r for r in results if r["status"] == "routed" and not r["violations"]]
        attachments = []
        for r in sorted(accepted, key=lambda r: r["metrics"]["routing_length_nm"])[:preview]:
            child = jobs.candidate(self.store.state(), r["candidate"])
            attachments.extend(observations.inspect(self.store, manifest, child, self.tech,
                                                     dict(views=["overview"], width_px=360))["attachments"])
        status = results[0]["status"] if len(results) == 1 else "ok"
        return dict(status=status, parent=parent, trials=results, attachments=attachments)

    def _trial(self, c, plan, spec, context, manifest):
        recipe = digest(spec)
        with self.store.transaction(dict(op="route", recipe=recipe, parent=c["id"])) as s:
            key = s["tried"].get(recipe) or next((k for k, row in s["candidates"].items()
                                                  if row["recipe_sha256"] == recipe), None)
            if key:
                return dict(status="unchanged", candidate=key, duplicate="recipe")
            charge(manifest, s, "trials")
        start = time.monotonic()
        directory = self.root / "candidates"
        with TemporaryDirectory(dir=directory) as tmp:
            child, routed = evidence.preview(Path(tmp), self.design, plan["inputs"]["short_wires"], spec=spec,
                                              parent=c["id"], action=context["action"])
            key = child["id"]
            child.update(violations=evidence.screen(manifest, evidence.block(Path(tmp), manifest), routed, child),
                         hypothesis=context["hypothesis"], view=context["view"], changed_nets=_changed(plan, routed),
                         seconds=time.monotonic()-start,
                         delta={k: v - c["metrics"][k] for k, v in child["metrics"].items()})
            # Serialize artifact publication and registration together. Two distinct
            # recipes can produce exactly the same GDS in concurrent requests.
            with self.store.transaction(dict(op="generated", candidate=key, recipe=recipe)) as s:
                s["tried"][recipe] = key
                if key in s["candidates"]:
                    return dict(status="unchanged", candidate=key, duplicate="gds")
                target = directory / key
                if target.exists():  # Orphaned by an interruption before COMMIT.
                    target.rename(directory / (key + ".orphan-" + str(time.time_ns())))
                Path(tmp).rename(target)
                s["candidates"][key] = child
        return dict(status="routed", candidate=key, **{k: child[k] for k in
                    ("changed_nets", "metrics", "violations", "delta", "seconds")})

    def _submit(self, candidate, defer, **options):
        _boolean(defer)
        job = jobs.schedule(self.store, self.manifest, candidate, **options)
        return job if defer or job.get("cached") else self.run(job["job"])

    def evaluate(self, candidate, stage=None, refine=False, defer=False):
        return self._submit(candidate, defer, stage=stage, refine=refine)

    def promote(self, candidate, incumbent, defer=False):
        return self._submit(candidate, defer, confirm=True, incumbent=incumbent)

    def run(self, job):
        manifest = self.manifest
        result = jobs.run(self.store, manifest, job)
        c = jobs.candidate(self.store.state(), result["candidate"])
        info = dict(result, record=c, qualified=policy.qualified(c, manifest))
        if result["status"] == "failed" and c["physical"].get("markers"):
            if remaining(manifest, self.store.state())["media"] and "bounds_nm" in c["physical"]["markers"][0]:
                info.update(observations.inspect(self.store, manifest, c, self.tech, dict(marker=0)))
            info["alternative"] = dict(op="inspect", candidate=c["parent"])
        return info

    def cancel(self, job):
        return jobs.cancel(self.store, job)

    def compare(self, parent, candidate, **options):
        state, manifest = self.store.state(), self.manifest
        a, b = (jobs.candidate(state, k) for k in (parent, candidate))
        comparison = observations.comparison(self.store, manifest, a, b, self.tech, **options)
        self.store.append(dict(op="compare", parent=parent, candidate=candidate,
                               delta=comparison["delta"], incomparable=comparison["incomparable"],
                               views=[item["id"] for item in comparison["attachments"]]))
        return dict(status="ok", **comparison)
