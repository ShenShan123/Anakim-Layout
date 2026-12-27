"""Repeat the transient losses from a family study with a fourfold smaller maximum step."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
from pathlib import Path

from anakim_layout.verification import families, postlayout, spice


def check(block, rows, args):
    tech = getattr(args, rows[0]["pdk"])
    c, pre, post, probes, stats = postlayout.prepare(block, tech, args)
    results = []
    widths = tuple(sorted({m.width for m in c.mos})) if stats["fingers"] >= 256 else ()
    for row in rows:
        if (row["gds_sha256"] != stats["gds_sha256"] or row["model_revision"] != stats["model_revision"]
                or row.get("lumped_nets", "") != stats.get("lumped_nets", "")):
            raise ValueError(f"layout or extraction changed for {c.topology}")
        corner = row["corner"]
        work = args.out / c.pdk / c.topology / corner
        _, cards = spice.model_cards(c.pdk, corner, stats["model_revision"], widths)
        result = {key: row[key] for key in ("category", "pdk", "topology", "corner", "condition_id")}
        for side, core, nodes in [("pre", pre, {n: n for n in probes}), ("post", post, probes)]:
            values = families.simulate(work / side, c, cards, core, nodes, float(row["vdd_v"]),
                                       float(row["temperature_c"]), args.ngspice, refine=True)
            (work / side / "metrics.json").write_text(json.dumps(values, indent=2, allow_nan=False) + "\n")
            result[side + "_functionality"] = values["functionality"]
        results.append(result)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sky130", type=Path, required=True)
    parser.add_argument("--gf180mcu", type=Path, required=True)
    parser.add_argument("--magic", default="magic")
    parser.add_argument("--ngspice", default="ngspice")
    parser.add_argument("--jobs", type=int, default=1)
    parser.set_defaults(lumped_supplies=False, corners=postlayout.CORNERS)
    args = parser.parse_args()
    arrays, *_ = families.dataset()
    with (args.library / "index.csv").open() as stream:
        paths = {r["design_id"]: (args.library / r["report"]).parent for r in csv.DictReader(stream)}
    groups = {}
    with args.results.open() as stream:
        for row in csv.DictReader(stream):
            if row["lost_function"] != "True" or row["category"] in arrays.SPAN or row["category"] == "ota":
                continue
            if row.get("refined") == "True":
                raise ValueError("comparison already used the smaller step")
            groups.setdefault(paths[row["design_id"]], []).append(row)
    if not groups:
        parser.error("no transient losses to repeat")
    args.out.mkdir(parents=True)
    with ThreadPoolExecutor(args.jobs) as pool:
        tasks = [pool.submit(check, block, rows, args) for block, rows in groups.items()]
        results = [row for task in tasks for row in task.result()]
    postlayout._csv(args.out / "refined.csv", results)


if __name__ == "__main__":
    main()
