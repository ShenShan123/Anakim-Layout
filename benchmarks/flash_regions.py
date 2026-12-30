"""Check the two 385-port flash layouts at the released DC biases with distributed extraction."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
import json
from pathlib import Path

import numpy as np

from anakim_layout.agents import electrical
from anakim_layout.verification import families, postlayout, rcnet, spice
from benchmarks.layout_tools import FLASH


def prepare(task):
    library, out, pdk, variant = task
    block = library / variant / pdk / "flash" / FLASH
    record = json.loads((block / "result.json").read_text())
    tech, args = electrical.environment(pdk, out / variant, postlayout.CORNERS)
    if args.simulator != "ngspice":
        raise ValueError("this comparison uses ngspice")
    c, pre, post, probes, stats = postlayout.prepare(block, tech, args)
    if stats.get("lumped_nets") or stats["distributed_nets"] != len(probes) or len(c.ports) != 385:
        raise ValueError("expected a distributed flash network with 385 ports")
    # A large flat array may need separate Newton starting values for every
    # segment on a split net. Map nodes before the exact DC-only reduction.
    wires = [line.split()[1:3] for line in post.splitlines() if line.startswith("R") and not line.startswith("Rstrip")]
    root = rcnet._components(wires, c.ports)
    by_root = {root(node): name for name, node in probes.items()}
    nodes = {node: by_root[root(node)] for pair in wires for node in pair if root(node) in by_root}
    conditions = electrical._rows(record, args.corners)
    return [(variant, c, pre, post, probes, nodes, stats, row, args) for row in conditions.values()]


def _node(name, ports):
    if name in ("VDD", "VIN", "OUT"):
        return name
    return ("xdut." if name in ports else "xdut.xcore.") + name


def compare(task):
    variant, c, pre, post, probes, nodes, stats, row, args = task
    corner = row["corner"]
    vdd, temp = float(row["vdd_v"]), float(row["temperature_c"])
    work = args.out / c.pdk / c.topology / corner
    a, b = work / "pre", work / "post"
    a.mkdir(parents=True)
    b.mkdir()
    widths = tuple(sorted({m.width for m in c.mos}))
    _, cards = spice.model_cards(c.pdk, corner, stats["model_revision"], widths)
    before, sweep, signals, measures = families.deck(c, cards, pre, {n: n for n in probes}, vdd, temp)
    after, *settings = families.deck(c, cards, post, probes, vdd, temp)
    if settings != [sweep, signals, measures] or sweep[0] != "dc":
        raise ValueError("inconsistent flash benches")

    names = sorted(set(probes) - {"VSS"})
    targets = " ".join(f"v({_node(n, c.ports)})" for n in names)
    before = before.replace("save v(out) i(vsup)", "save all")
    before = before.replace("\nquit", f"\nwrdata guesses.dat {targets}\nquit")
    spice.run(a, "functional", before, args.ngspice)
    baseline = families.measurements(a, c, vdd, sweep, signals, measures)
    guesses = np.loadtxt(a / "guesses.dat", ndmin=2)
    if guesses.shape != (3, len(names)+1) or not np.isfinite(guesses).all():
        raise ValueError("missing schematic flash biases")

    parts = after.split(".subckt flat ", 1)[1].split(".ends", 1)[0].splitlines()[1:]
    active = set()
    for line in parts:
        active.update(line.split()[1:5] if line.startswith("X") else line.split()[1:3])
    traces = []
    for i, (bias, *values) in enumerate(guesses):
        # .nodeset only initializes Newton iteration. Leave the supplies,
        # input, MOS models, extracted network and final tolerances unchanged.
        volts = dict(zip(names, values, strict=True), VSS=0.)
        hints = [f".nodeset v(xdut.xcore.{n})={volts[nodes[n]]}"
                 for n in sorted(active-set(c.ports)) if n in nodes]
        hints.extend(f".nodeset v({_node(n, c.ports)})={volts[n]}"
                     for n in sorted(set(c.ports) - {"VSS", "VDD", "VIN"}))
        text = after.replace(".control", "\n".join([*hints, ".control"]))
        text = text.replace(" ".join(sweep), f"dc {sweep[1]} {bias:g} {bias:g} 1")
        point = b / f"point{i}"
        point.mkdir()
        spice.run(point, "functional", text, args.ngspice, timeout=900)
        traces.append((point / "traces.dat").read_text().strip())
    (b / "traces.dat").write_text("\n".join(traces)+"\n")
    extracted = families.measurements(b, c, vdd, sweep, signals, measures)
    result = dict(variant=variant, **postlayout.compare(row, baseline, extracted), **stats)
    (work / "result.json").write_text(json.dumps(result, indent=2, allow_nan=False)+"\n")
    if not result["reproduced"]:
        raise ValueError(f"schematic replay failed in {work}")
    print(c.pdk, variant, corner, result["post_functionality"], result["post_dc_gain"], flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True, help="output of benchmarks.layout_tools")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    tasks = [(args.library, args.out, pdk, variant) for pdk in ("sky130", "gf180mcu")
             for variant in ("straight", "stage")]
    with ProcessPoolExecutor(args.jobs) as pool:
        groups = pool.map(prepare, tasks)
        rows = list(pool.map(compare, (task for group in groups for task in group)))
    with (args.out / "flash.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
