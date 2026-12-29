"""Compare three fixed-size layout sweeps and their paired simulation reports."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from anakim_layout import actions, build, circuit, plans
from anakim_layout.agents import media
from anakim_layout.tech import TECHS
from anakim_layout.verification import batch, pex, postlayout


RELEASE = Path(__file__).resolve().parents[1] / "docs/release"
MODES = ("compact", "short", "refine")
METRICS = {"ota": "unity_hz", "opamp": "tracking_error_v", "bandgap": "ref_v", "ldo": "droop_v"}
WINDOWS = {"opamp": (500e-9, 600e-9), "bandgap": (800e-9, 1e-6), "ldo": (1.8e-6, 2e-6)}


def read(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def library(path, expected):
    summary = json.loads((path / "summary.json").read_text())
    rows = read(path / "index.csv")
    if (not summary["clean"] or summary["passed"] != len(expected) or len(rows) != len(expected)
            or set(summary["negative_controls"]) != {r["pdk"] for r in expected}
            or [r["design_id"] for r in rows] != [r["design_id"] for r in expected]
            or (path.name == "compact" and rows != expected)):
        raise ValueError(f"incomplete or changed selection in {path}")
    return rows


def physical(root, source, rows, work):
    """Check saved device definitions and replay the refined routing from its plan."""
    identity = ("pdk", "category", "topology", "design_id", "representative", "fingers", "symmetry_pairs")
    result = {k: source[k] for k in identity}
    cells = batch.BlockArray()
    members = None
    for mode, row in zip(MODES, rows, strict=True):
        path = root / mode / row["report"]
        data = json.loads(path.read_text())
        gds = root / mode / row["gds"]
        digest = sha256(gds.read_bytes()).hexdigest()
        if (any(row[k] != source[k] for k in identity)
                or any(row[k] != "True" for k in ("passed", "drc_clean", "lvs_clean"))
                or data["design_id"] != source["design_id"] or digest != row["gds_sha256"]
                or digest != data["gds_sha256"] or data["area_um2"] != float(row["area_um2"])
                or not data["passed"] or not data["lvs"]["clean"] or not data["drc"]["clean"]
                or data["drc"]["violations"] or row["drc_violations"] != "0"
                or data["short_wires"] != (mode != "compact") or data.get("refine_wires", False) != (mode == "refine")):
            raise ValueError(f"inconsistent verification report {path}")
        cells.add(gds)
        current = Counter((i["name"], i["cell"]) for i in data["instances"])
        if members is not None and members != current:
            raise ValueError(f"device cells changed in {path}")
        members = current
        result[mode + "_area_um2"] = data["area_um2"]
        result[mode + "_wire_nm"] = data["routing_length_nm"]
        result[mode + "_gds_sha256"] = digest
    if (result["refine_area_um2"] > result["short_area_um2"]
            or result["refine_wire_nm"] > result["short_wire_nm"]):
        raise ValueError(f"refinement regressed in {path}")
    design = circuit.Design(data["phase"], data["category"], data["topology"], data["pdk"],
                            data["design_id"], data["sizes"])
    plan = path.with_name("plan.json")
    saved = plans.read(plan)
    replay = build._generate(design, work, True, True, refine_wires=True, replay=saved)
    actions.check_requirements(replay.network, TECHS[design.pdk], saved["placement"], replay.record)
    if (replay.gds.read_bytes() != gds.read_bytes() or replay.record["plan_sha256"] != data["plan_sha256"]
            or sha256(plan.read_bytes()).hexdigest() != data["plan_sha256"]
            or replay.record["routing_length_nm"] != data["routing_length_nm"]):
        raise ValueError(f"replay differs in {path}")
    return dict(result, drc_violations=row["drc_violations"], lvs_clean=row["lvs_clean"])


def check_samples(directory, category, data):
    """Recompute clamped gm or output extrema from the paired raw ngspice tables."""
    for side in ("pre", "post"):
        work = directory / side
        if category == "ota":
            x, y = np.loadtxt(work / "dc.dat", usecols=(0, 1), unpack=True)
            if list(x) != [-.001, 0, .001]:
                raise ValueError(f"unexpected clamp sweep in {work}")
            measured = {"gm_s": (y[-1] - y[0]) / .002}
        else:
            start, stop = WINDOWS[category]
            x, y = np.loadtxt(work / "traces.dat", usecols=(0, 1), unpack=True)
            if (x[0] > start or x[-1] < stop - 1e-15 or not np.all(np.diff(x) > 0)
                    or "let trace0 = v(out)\n" not in (work / "functional.cir").read_text()):
                raise ValueError(f"incomplete output waveform in {work}")
            samples = np.r_[np.interp([start, stop], x, y), y[(x > start) & (x < stop)]]
            measured = {"low_v": samples.min(), "high_v": samples.max()}
        for key, value in measured.items():
            if not isclose(value, data[f"{side}_{key}"], rel_tol=1e-10, abs_tol=1e-13):
                raise ValueError(f"{key} differs from samples in {work}")


def electrical(root, layout, corner):
    """Require identical released conditions and schematic measurements across runs."""
    record = {k: layout[k] for k in ("pdk", "category", "topology", "design_id")}
    metric = METRICS[layout["category"]]
    for mode in MODES:
        path = root / f"pex-{mode}" / layout["pdk"] / layout["topology"] / corner / "result.json"
        data = json.loads(path.read_text())
        shared = {k: v for k, v in data.items() if k.startswith(("pre_", "release_")) or k in (
            "condition_id", "temperature_c", "vdd_v", "model_revision", "reproduced")}
        if mode == "compact":
            baseline = shared
            record.update(corner=corner, condition_id=data["condition_id"], reproduced=data["reproduced"],
                          release=data["release_functionality"], schematic=data["pre_functionality"],
                          metric=metric, pre_value=data["pre_" + metric])
        if (shared != baseline or data["corner"] != corner or data["gds_sha256"] != layout[mode + "_gds_sha256"]
                or any(data[k] != layout[k] for k in ("pdk", "topology", "design_id"))
                or data["fingers"] != int(layout["fingers"]) or data.get("refined")):
            raise ValueError(f"unpaired comparison in {path}")
        check_samples(path.parent, layout["category"], data)
        record[mode] = data["post_functionality"]
        record[mode + "_value"] = data["post_" + metric]
        record[mode + "_gm_s"] = data.get("post_gm_s")
        record[mode + "_span_v"] = data["post_high_v"] - data["post_low_v"] if layout["category"] in WINDOWS else None
        record[mode + "_lumped"] = bool(data.get("lumped_nets"))
    return record


def amplifier_views(root, out):
    """Show the same GF180MCU channel and FF scoring window before and after refinement."""
    frames, traces = [], []
    for mode in ("short", "refine"):
        folder = root / mode / "gf180mcu/opamp/ag_sau_cfcc"
        geometry = json.loads((folder / "result.json").read_text())
        frames.append(media.Frame(mode, folder / geometry["gds"], TECHS["gf180mcu"],
                                  plans.read(folder / "plan.json"), geometry))
        traces.append(root / f"pex-{mode}/gf180mcu/ag_sau_cfcc/FF")
    comparison = media.compare(*frames, layers=["met2", "met3", "via2"],
                               viewport_nm=[0, -3200, 79000, 10800], width_px=1000)
    for frame, view in zip(frames, comparison["attachments"][:2], strict=True):
        (out / f"{frame.candidate}.svg").write_text(view["data"] + "\n")
    wave, = media.waveform(*traces, probe="v(out)", window_ns=[500, 600])["attachments"]
    (out / "response.svg").write_text(wave["data"] + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="parent of the three builds and pex-* runs")
    parser.add_argument("--out", type=Path, required=True, help="new directory for comparison tables and figures")
    args = parser.parse_args()
    expected = [r for r in read(RELEASE / "index.csv") if r["category"] in METRICS]
    libraries = [library(args.root / mode, expected) for mode in MODES]
    with TemporaryDirectory() as tmp:
        layouts = [physical(args.root, source, rows, Path(tmp))
                   for source, *rows in zip(expected, *libraries, strict=True)]
    cases = [electrical(args.root, layout, corner) for layout in layouts if layout["pdk"] in pex.MAGIC_VARIANTS
             for corner in postlayout.CORNERS]
    args.out.mkdir(parents=True)
    postlayout._csv(args.out / "layouts.csv", layouts)
    postlayout._csv(args.out / "corners.csv", cases)
    amplifier_views(args.root, args.out)
    print(f"{len(layouts)} replayed layouts and {len(cases)} paired conditions")


if __name__ == "__main__":
    main()
