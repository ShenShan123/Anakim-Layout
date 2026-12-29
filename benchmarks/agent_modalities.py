"""Prepare blinded mux evidence packs and score paired responses.

Use a verified SKY130 tg_mux session with compact, short and VSS-plate
candidates evaluated at TT, SS and FF. Requires the optional KLayout Python
package and librsvg. Pass participants only their pack, never the study root.
"""

import argparse
from base64 import b64decode, b64encode
from collections import defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import shutil
import statistics
import subprocess
import time
from xml.etree import ElementTree as ET

import numpy as np

from anakim_layout.agents import Session, evidence, media, observations
from anakim_layout.agents.store import file_hash, read, write


CAMERA = dict(viewport_nm=[29700, -820, 32700, 1280], width_px=420, layers=["met2", "via2", "met3"])
POINT = [30800, 305]
CORNERS = ("TT", "SS", "FF")
CONDITIONS = {"structured": [], "aligned": ["aligned"], "sections": ["aligned", "sections"],
              "waveform": ["aligned", "waveform"], "video": ["aligned", "video"]}
TOLERANCES = dict(crossing_ns=.01, mean_uv=.25)
COSTS = ("seconds", "retries", "input_tokens", "image_tokens", "output_tokens", "cost_usd")
QUESTIONS = dict(
    trunk_net="Net on the horizontal conductor at the probe in frame 2",
    riser_net="Net on the vertical conductor there",
    cut_layer="Layer name required to join these two routing layers",
    contact="Boolean. Does a cut join them at the probe in frame 2?",
    contact_y_nm="Center y in nm of the cut on that vertical conductor in frame 2",
    crossing_ns="Time in ns when the signed voltage difference falls through +40 µV, within 0.01 ns",
    mean_uv="Signed time average of the voltage difference in µV, within 0.25 µV",
    regression_frame="First frame whose wire length increased from the preceding frame",
    increase_nm="That wire length increase in nm",
    winner="Frame minimizing worst-corner extracted error with no area increase over frame 0",
    worst_corner="Corner setting the winning frame's largest error",
)


def _validated(session):
    """Use pinned historical evidence without calling a current placement or scoring policy."""
    state, manifest = session.store.state(), session.manifest
    if manifest["design"]["topology"] != "tg_mux" or session.tech.name != "sky130":
        raise ValueError("expected a SKY130 tg_mux session")
    candidates = state["candidates"]
    compact, short = (candidates[state["baselines"][k]] for k in ("compact", "short"))
    if compact["id"] == short["id"] or short["parent"] != compact["id"]:
        raise ValueError("expected distinct consecutive compact and short frames")
    plate, = [c for c in candidates.values() if c["parent"] == short["id"] and
              c["action"]["action"] == "set_mim_bottom" and c["action"]["net"] == "VSS"]
    frames, records, directories = [], [], []
    inputs = manifest["pins"]["electrical"]
    for i, c in enumerate((compact, short, plate)):
        evidence.validate(session.root, manifest, c)
        frame = observations.frame(session.root, manifest, c, session.tech)
        geom, sim = frame.geometry, c["simulation"]
        if (c["physical"]["status"] != "pass" or sim["status"] != "pass" or sim["inputs"] != inputs
                or sim["gds_sha256"] != geom["gds_sha256"] or geom["gds_sha256"] != c["id"]
                or not geom["passed"] or not geom["drc"]["clean"] or not geom["lvs"]["clean"]
                or geom["design_id"] != manifest["design"]["design_id"]
                or geom["mim_bottom"]["CO"] != ("VSS" if i == 2 else "OUT")
                or sim["extraction"]["lumped_nets"] or set(sim["measurements"]) != set(CORNERS)):
            raise ValueError("candidate lacks comparable physical and electrical evidence")
        work = session.root / sim["directory"] / "sky130/tg_mux"
        errors = {}
        for corner in CORNERS:
            raw = read(work / corner / "result.json")
            if (raw["condition_id"] != inputs["condition_ids"][corner] or raw["gds_sha256"] != c["id"]
                    or raw["corner"] != corner or raw["design_id"] != geom["design_id"]
                    or raw.get("refined") or not raw["reproduced"] or raw["pre_functionality"] != "functional"
                    or raw["post_functionality"] != "functional"
                    or any(sim["measurements"][corner].get(k) != v for k, v in raw.items())):
                raise ValueError(f"stale or mismatched measurements for {corner}")
            errors[corner] = raw["post_max_error_v"]
        frames.append(frame)
        directories.append(work / "SS")
        records.append(dict(frame=i, area_um2=geom["area_um2"], wire_nm=geom["routing_length_nm"],
                            max_error_v=errors))
    return frames, records, directories


def _geometry(frame):
    """Deduplicate the actual GDS rectangles, validating route names against LVS probes."""
    probes = {}
    shapes = {}
    for x in (30800, 31600):
        for y in (305, 890):
            hits = media.inspect(frame, views=[], point_nm=[x, y], layers=CAMERA["layers"])["hits"]
            probes[x, y] = {h["layer"]: h["net"] for h in hits}
            for hit in hits:
                if hit.get("extracted_net") != hit["net"]:
                    raise ValueError("inconsistent or missing LVS probe, install the sweep extra")
                shapes[hit["id"]] = [hit["layer"], hit["net"], *hit["bounds_nm"]]
    selected = probes[tuple(POINT)]
    center, = [y for (x, y), hits in probes.items() if x == POINT[0] and "via2" in hits]
    key = dict(trunk_net=selected["met2"], riser_net=selected["met3"], cut_layer="via2",
               contact="via2" in selected, contact_y_nm=center)
    return sorted(shapes.values()), key


def _samples(parent, child):
    """Use the raw time grids for the key and a common 0.1 ns grid in all prompts."""
    rows = [media._trace(d, "OUT") for d in (parent, child)]
    (_, _, a, ya), (_, _, b, yb) = rows
    knots = np.unique(np.concatenate(([11., 12.], a[(11 < a) & (a < 12)], b[(11 < b) & (b < 12)])))

    def delta(t):
        return (np.interp(t, b, yb) - np.interp(t, a, ya))*1e6

    values = delta(knots)
    i, = np.flatnonzero((values[:-1] > 40) & (values[1:] <= 40))
    crossing = float(np.interp(40, values[i:i+2][::-1], knots[i:i+2][::-1]))
    mean = float(np.dot(np.diff(knots), (values[:-1]+values[1:])/2))
    if not math.isclose(mean, 1e6*(rows[1][0]["post_high_v"]-rows[0][0]["post_high_v"]), abs_tol=1e-6):
        raise ValueError("OUT waveform does not reproduce the scored high window")
    samples = delta(np.linspace(11, 12, 11)).round(4).tolist()
    return samples, dict(crossing_ns=crossing, mean_uv=mean), [r[1]["sha256"] for r in rows]


def _decisions(menu):
    pairs = zip(menu, menu[1:])
    prev, changed = next((a, b) for a, b in pairs if b["wire_nm"] > a["wire_nm"])
    best = min((r for r in menu if r["area_um2"] <= menu[0]["area_um2"]), key=lambda r: max(r["max_error_v"].values()))
    return dict(regression_frame=changed["frame"], increase_nm=changed["wire_nm"]-prev["wire_nm"],
                winner=best["frame"], worst_corner=max(best["max_error_v"], key=best["max_error_v"].get))


def _prompt(menu, boxes, samples):
    return dict(
        instructions="Use only this prompt and all PNGs beside it, if any. No external lookups, scripts or calculations "
                     "with tools. Answer once with a single JSON object using all question keys, no prose. "
                     "Use numbers for frame indices and quantities. Each frame passed block verification and function.",
        questions=QUESTIONS,
        candidates_in_edit_order=menu,
        geometry=dict(frame=2, probe_nm=POINT, layers=dict(met2="blue", via2="white", met3="orange"),
                      columns=["layer", "net", "left_nm", "bottom_nm", "right_nm", "top_nm"], boxes=boxes),
        waveform=dict(signal="SS extracted OUT, frame 2 minus frame 1", units="µV", window_ns=[11, 12],
                      samples_every_0_1_ns_including_endpoints=samples, interpolation="linear"),
    )


def _sheet(images, labels, columns):
    width = max(row["width_px"] for row in images)
    height = max(row["height_px"] for row in images) + 32
    pieces = []
    for i, (img, label) in enumerate(zip(images, labels, strict=True)):
        x, y = (i % columns)*width, (i//columns)*height
        encoded = b64encode(img["data"].encode()).decode()
        pieces.append(f'<text x="{x+10}" y="{y+21}" font-weight="bold">{label}</text>')
        pieces.append(f'<image x="{x}" y="{y+32}" width="{img["width_px"]}" height="{img["height_px"]}" '
                      f'href="data:image/svg+xml;base64,{encoded}"/>')
    return media._svg(width*columns, height*math.ceil(len(images)/columns), pieces)


def _visuals(frames, directories, records):
    first, parent, child = frames
    pair = media.compare(parent, child, **CAMERA)["attachments"][:2]
    yield "aligned", _sheet(pair, ["Frame 1", "Frame 2"], 2)
    sections = media.inspect(child, point_nm=POINT, views=["section_x", "stack_3d"], **CAMERA)["attachments"]
    yield "sections", _sheet(sections, ["Frame 2", "Frame 2"], 2)
    yield "waveform", media.waveform(*directories[1:], probe="OUT", window_ns=[11, 12])["attachments"][0]["data"]
    movie = media.branch([first, parent, child], ["compact", "short", "plate"], **CAMERA)
    images, labels = [], []
    for i, (node, entry) in enumerate(zip(ET.fromstring(movie["attachments"][0]["data"]).findall(".//{*}image"),
                                          movie["frames"], strict=True)):
        raw = b64decode(node.get("href").split(",")[1])
        meta = json.loads(ET.fromstring(raw).find("{*}metadata").text)
        if (entry["svg_sha256"] != sha256(raw).hexdigest() or meta["gds_sha256"] != frames[i].plan["gds_sha256"]
                or entry["routing_length_nm"] != records[i]["wire_nm"]):
            raise ValueError("branch frame differs from candidate")
        images.append(dict(meta, data=raw.decode()))
        labels.append(f'Frame {i}    ·    {records[i]["wire_nm"]} nm')
    yield "video", _sheet(images, labels, 3)


def _png(svg, path):
    if binary := shutil.which("rsvg-convert"):
        subprocess.run([binary, "-o", path], input=svg.encode(), check=True, timeout=30)
    else:
        # On Debian the system bindings are separate from the project venv.
        code = """import gi, sys
gi.require_version("Rsvg", "2.0")
from gi.repository import Rsvg
pix = Rsvg.Handle.new_from_data(sys.stdin.buffer.read()).get_pixbuf()
pix.savev(sys.argv[1], "png", [], [])
"""
        subprocess.run(["/usr/bin/python3", "-c", code, path], input=svg.encode(), check=True, timeout=30)


def prepare(session, out):
    if out.exists() and any(out.iterdir()):
        raise ValueError("choose a fresh output directory")
    frames, records, directories = _validated(session)
    boxes, geometry = _geometry(frames[-1])
    samples, timing, hashes = _samples(*directories[1:])
    key = dict(**geometry, **timing, **_decisions(records))
    if key.keys() != QUESTIONS.keys():
        raise ValueError("incomplete scoring key")
    prompt = _prompt(records, boxes, samples)
    assets = out / "assets"
    assets.mkdir(parents=True)
    costs = {}
    start = time.monotonic()
    for name, svg in _visuals(frames, directories, records):
        path = assets / f"{name}.png"
        _png(svg, path)
        costs[name] = dict(sha256=file_hash(path), seconds=time.monotonic()-start, bytes=path.stat().st_size)
        start = time.monotonic()
    for condition, names in CONDITIONS.items():
        folder = out / "packs" / condition
        folder.mkdir(parents=True)
        (folder / "prompt.json").write_text(json.dumps(prompt, ensure_ascii=False, indent=1) + "\n")
        for name in names:
            shutil.copyfile(assets / f"{name}.png", folder / f"{name}.png")
    report = dict(key=key, prompt_sha256=file_hash(out / "packs/structured/prompt.json"),
                  design_id=session.design.design_id, gds_sha256=[f.plan["gds_sha256"] for f in frames],
                  manifest_sha256=file_hash(session.store.manifest), trace_sha256=hashes, assets=costs)
    write(out / "study.json", report)
    return dict(packs=list(CONDITIONS), prompt_sha256=report["prompt_sha256"])


def _correct(answer, key):
    def match(name, expected):
        actual = answer.get(name)
        if name in TOLERANCES:
            return type(actual) in (int, float) and abs(actual-expected) <= TOLERANCES[name]
        if type(expected) is int:
            return type(actual) in (int, float) and actual == expected
        return type(actual) is type(expected) and actual == expected
    return {k: match(k, v) for k, v in key.items()}


def score(out, responses):
    study = read(out / "study.json")
    for condition, names in CONDITIONS.items():
        directory = out / "packs" / condition
        expected = {"prompt.json": study["prompt_sha256"]}
        expected.update({f"{k}.png": study["assets"][k]["sha256"] for k in names})
        if {p.name: file_hash(p) for p in directory.iterdir()} != expected:
            raise ValueError(f"modified pack {condition}")
    if not isinstance(responses, list) or not responses:
        raise ValueError("expected a nonempty response array")
    models, paired = set(), defaultdict(dict)
    for row in responses:
        if not isinstance(row, dict) or not {"condition", "seed", "model", "answer"} <= row.keys():
            raise ValueError("each row requires condition, seed, model and answer")
        condition, seed, model = row["condition"], row["seed"], row["model"]
        if (type(seed) is not int or not isinstance(model, str) or not model.strip() or not isinstance(condition, str)
                or condition not in CONDITIONS or condition in paired[seed] or not isinstance(row["answer"], dict)):
            raise ValueError("invalid or duplicate response")
        models.add(model)
        costs = {k: row.get(k) for k in COSTS}
        if any(v is not None and (type(v) not in (int, float) or not math.isfinite(v) or v < 0)
               for v in costs.values()):
            raise ValueError("expected nonnegative finite cost measurements or null")
        correct = _correct(row["answer"], study["key"])
        assets = [study["assets"][k] for k in CONDITIONS[condition]]
        paired[seed][condition] = dict(correct=correct, score=sum(correct.values()), **costs,
                                       render_seconds=sum(a["seconds"] for a in assets),
                                       image_bytes=sum(a["bytes"] for a in assets))
    if len(models) != 1 or any(set(group) != set(CONDITIONS) for group in paired.values()):
        raise ValueError("all seeds require all five conditions and the same model")
    summary = {}
    for condition in CONDITIONS:
        reference = "structured" if condition in ("structured", "aligned") else "aligned"
        rows = [g[condition] for g in paired.values()]
        deltas = [g[condition]["score"]-g[reference]["score"] for g in paired.values()]
        costs = {k: sum(r[k] for r in rows) if all(r[k] is not None for r in rows) else None
                 for k in (*COSTS, "render_seconds", "image_bytes")}
        summary[condition] = dict(mean_score=statistics.mean(r["score"] for r in rows), versus=reference,
                                  wins=sum(n > 0 for n in deltas), ties=deltas.count(0),
                                  losses=sum(n < 0 for n in deltas), totals=costs)
    # Assets are generated once, then shared across packs and rounds. Per-pack
    # totals describe the work it would take to render each response separately.
    return dict(model=models.pop(), seeds=sorted(paired), maximum=len(QUESTIONS), summary=summary, results=paired,
                prompt_sha256=study["prompt_sha256"],
                one_time_render_seconds=sum(a["seconds"] for a in study["assets"].values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "score"])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--session", type=Path)
    parser.add_argument("--responses", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        if not args.session:
            parser.error("prepare requires --session")
        result = prepare(Session(args.session), args.out)
    else:
        if not args.responses:
            parser.error("score requires --responses")
        result = score(args.out, read(args.responses))
        write(args.out / "scores.json", result)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
