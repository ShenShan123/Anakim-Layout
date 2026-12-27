"""Separate the SKY130 LC-stage control response from its zero-energy startup."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil

import numpy as np

from anakim_layout.verification import families, postlayout, spice


# All three runs see the same PWL breakpoints and 1 ns transitions.
STIMULUS = "Vctrl ctrl 0 PWL(0 '0.25*vd' 100n '0.25*vd' 101n '0.75*vd')"
EDGES_NS = (100, 2000, 3500, 12000, 16000)
LEVELS = {"held": (.25,) * 5, "step": (.75,) * 5, "pulse": (.25, .75, .25, .75, .25)}
WINDOWS_NS = {"initial": (70, 95), "late": (450, 500), "before": (1900, 2000),
              "high": (3400, 3500), "return": (4900, 5000), "before2": (11000, 12000),
              "high2": (15000, 16000), "return2": (19000, 20000)}
STOP_NS = WINDOWS_NS["return2"][1]


def extend(text, sweep, mode):
    command = " ".join(sweep)
    if (text.count(STIMULUS) != 1 or text.count(command) != 1
            or sweep[:4] != ["tran", "1n", "500n", "0"] or sweep[5:] != ["UIC"]):
        raise ValueError("expected the released LC stage startup bench")
    points = ["0 '0.25*vd'"]
    last = .25
    for ns, level in zip(EDGES_NS, LEVELS[mode], strict=True):
        points.append(f"{ns}n '{last}*vd' {ns + 1}n '{level}*vd'")
        last = level
    text = text.replace(STIMULUS, "Vctrl ctrl 0 PWL(" + " ".join(points) + ")")
    return text.replace(command, command.replace("500n", f"{STOP_NS}n"))


def run(work, text, sweep, mode, ngspice):
    work.mkdir(parents=True)
    spice.run(work, "response", extend(text, sweep, mode), ngspice)
    data = np.loadtxt(work / "traces.dat", ndmin=2)
    t = data[:, 0]
    limit = families._number(sweep[4])
    if (len(t) < 3 or data.shape[1] != 4 or not np.isfinite(data).all() or not 0 < t[0] <= limit
            or abs(t[-1] - STOP_NS * 1e-9) > 1e-15 or np.diff(t).min() <= 0 or np.diff(t).max() > limit * 1.001):
        raise ValueError(f"incomplete diagnostic transient in {work}")
    return {name + "_v": families.measure(t, data[:, 1], "avg", (a * 1e-9, b * 1e-9))
            for name, (a, b) in WINDOWS_NS.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--block", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--sky130", required=True, type=Path)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--magic", default="magic")
    parser.add_argument("--ngspice", default="ngspice")
    parser.set_defaults(corners=postlayout.CORNERS, lumped_supplies=False)
    args = parser.parse_args()
    if args.jobs < 1 or args.out.exists():
        parser.error("expected positive jobs and a new output directory")
    for tool in ("magic", "ngspice"):
        path = shutil.which(getattr(args, tool))
        if not path:
            parser.error(f"cannot find executable for {tool}")
        setattr(args, tool, Path(path).resolve())
    record = json.loads((args.block / "result.json").read_text())
    if record["topology"] != "sky_at_1197" or record["pdk"] != "sky130":
        parser.error("expected a verified SKY130 sky_at_1197 block")
    conditions = postlayout.conditions([record], args.corners)
    args.out.mkdir(parents=True)
    c, pre, post, probes, stats = postlayout.prepare(args.block, args.sky130, args)
    if stats.get("lumped_nets"):
        raise ValueError("unexpected reduced extraction")
    rows, groups = [], []
    with ThreadPoolExecutor(args.jobs) as pool:
        for refine in (False, True):
            for corner in args.corners:
                row = conditions[record["design_id"], corner]
                _, cards = spice.model_cards(c.pdk, corner, record["model_revision"])
                vdd = float(row["vdd_v"])
                for side, core, nodes in (("pre", pre, {n: n for n in probes}), ("post", post, probes)):
                    text, sweep, signals, _ = families.deck(
                        c, cards, core, nodes, vdd, float(row["temperature_c"]), refine=refine)
                    if signals[0] != "v(out)":
                        raise ValueError("unexpected output probe")
                    folder = args.out / ("refined" if refine else "standard") / corner / side
                    meta = {k: row[k] for k in ("pdk", "topology", "design_id", "condition_id", "corner", "vdd_v")}
                    meta.update(gds_sha256=stats["gds_sha256"], model_revision=stats["model_revision"], side=side,
                                max_step_s=families._number(sweep[4]))
                    tasks = {m: pool.submit(run, folder / m, text, sweep, m, args.ngspice) for m in LEVELS}
                    groups.append((meta, tasks))
        for meta, tasks in groups:
            held = tasks["held"].result()
            for mode, task in tasks.items():
                values = task.result()
                changes = {k + "_minus_held_v": values[k + "_v"] - held[k + "_v"] for k in WINDOWS_NS}
                rows.append(dict(**meta, mode=mode, **values, **changes))
    postlayout._csv(args.out / "response.csv", rows)


if __name__ == "__main__":
    main()
