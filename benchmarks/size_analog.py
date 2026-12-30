"""Screen released analog sizes, compare routed areas and verify finalists with KLayout."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
import json
from pathlib import Path

import numpy as np
import pandas as pd

from anakim_layout import build, circuit, cli, placement, plans
from anakim_layout.tech import TECHS
from anakim_layout.verification import families, performance


def headroom(rows, rules):
    """Smallest fractional distance inside any applicable limit at any corner."""
    result = np.full(len(rows), np.inf)
    for rule in rules:
        x = rows[rule.metric].to_numpy()
        if rule.scale == "VDD":
            x = x / rows.vdd_v.to_numpy()
        if rule.value == "magnitude":
            x = abs(x)
        for sign, bound in ((1, rule.minimum), (-1, rule.maximum)):
            if np.isfinite(bound):
                distance = sign * (x - bound) / abs(bound)
                if rule.pvt == "nominal":
                    distance = np.where(rows.temperature_c == 25, distance, np.inf)
                result = np.minimum(result, distance)
    return pd.Series(result, index=rows.index).groupby(rows.design_id).min()


def screen(category):
    """Score three sibling rows together using the release's full-pass check."""
    families.dataset()
    from anakim.dataset.operation import PROBES, design_status
    from anakim.dataset.performance import FINAL_TARGETS
    from anakim.dataset.phases import Dataset
    from anakim.dataset.specifications import limits

    ds = Dataset("phase1", circuit.ANAKIM / "data/releases")
    sizing = list(ds.variables(category))
    fields = ["topology", "pdk", "split", "design_id", "corner", "temperature_c", "vdd_v",
              "functionality", "status", *PROBES.get(category, "").split(), *sizing, *FINAL_TARGETS[category]]
    rows = ds.table(category, list(dict.fromkeys(fields)))
    rows = rows[rows.pdk.isin(TECHS)]
    scores = design_status(category, rows).set_index("design_id")
    scores["violations"] = scores.missing_metrics + scores.outside_limits
    scores["headroom"] = headroom(rows, limits()[category])
    scores = scores.join(rows.pivot(index="design_id", columns="corner", values="functionality"))
    scores = scores.join(rows[rows.corner == "TT"].set_index("design_id")[sizing])

    def candidates(frame):
        cases = []
        for r in frame.to_dict("records"):
            design = circuit.Design(ds.phase, category, name, pdk, r["design_id"],
                                    {k: float(r[k]) for k in sizing},
                                    {k: r[k] for k in performance.TEMPERATURES})
            cases.append(dict(design=asdict(design), violations=r["violations"],
                              functional=r["original_points"], full_pass=r["full_pass"],
                              headroom=r["headroom"] if r["full_pass"] else None))
        return cases

    groups = []
    for (name, pdk), group in scores.groupby(["topology", "pdk"]):
        if len(group) != circuit.release_cells()[name, pdk]:
            raise ValueError(f"incomplete sizing table for {name} on {pdk}")
        # Use device sizes only to shortlist. Final area comes from the routed masks.
        widths = 0
        for inst in circuit.graph(name)["instances"].values():
            if "model" in inst:
                count = inst.get("multiplicity", 1)
                widths += group[inst["size"]] * (group[count] if isinstance(count, str) else count)
        group = group.assign(widths=widths).reset_index()
        size_order = [k for k in ("ccpf", "rbk") if k in sizing] + ["widths", "design_id"]
        ranked = group.sort_values(["full_pass", "original_points", "violations", *size_order],
                                   ascending=[False, False, True] + [True] * len(size_order))
        reserve = group[group.full_pass].sort_values(["headroom", "design_id"], ascending=[False, True])
        groups.append(dict(designs=len(group), passing=len(reserve), candidates=candidates(ranked.head(12)),
                           reserve=candidates(reserve.head(10))))
    return groups


def place(group):
    """Minimize area without trading away functional corners or successful measurements."""
    for key in ("candidates", "reserve"):
        if not group[key]:
            continue
        best = group[key][0]
        for case in group[key]:
            if (case["functional"], case["violations"]) != (best["functional"], best["violations"]):
                break
            d = circuit.Design(**case["design"])
            tech = TECHS[d.pdk]
            plan = placement.select_plan(circuit.load(d.topology, d.pdk, d.sizes), tech)
            case["area_nm2"] = placement._routed_area(plan, tech)
            case["wire_nm"] = plan.channel.length
        if key == "reserve":
            group[key] = [r for r in group[key] if r["headroom"] >= .8 * best["headroom"]]
        group[key].sort(key=lambda row: (row.get("area_nm2", float("inf")), row.get("wire_nm")))
    return group


def produce(case, out, reserve):
    design = circuit.Design(**case["design"])
    if not reserve:
        return build.build(design, out)
    tech = TECHS[design.pdk]
    c = circuit.load(design.topology, design.pdk, design.sizes)
    options = [placement.select_plan(c, tech, refine_wires=refine) for refine in (False, True)]
    winner = min(options, key=lambda p: (placement._routed_area(p, tech), p.channel.length))
    return build.build(design, out, recipe=plans.recipe(c, winner))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=6)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--reserve", action="store_true", help="also build a second size with more margin")
    mode.add_argument("--trial", type=Path, help="replay a local sizing trial's plan.json")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    tree, _ = cli.inventory()
    expected = circuit.selected_cells({t for t, cat in tree.items() if cat in performance.CATEGORIES}, TECHS)
    out = cli.output_root(parser, args.out)
    if args.trial:
        saved = plans.read(args.trial)
        design = performance.trial_design(saved["inputs"])
        row = build.build(design, out, replay=saved)
        print(out / row["report"])
        if not row["passed"]:
            raise SystemExit(1)
        return
    with ProcessPoolExecutor(args.jobs) as pool:
        groups = [group for result in pool.map(screen, performance.CATEGORIES) for group in result]
        first = [g["candidates"][0]["design"] for g in groups]
        if {(r["topology"], r["pdk"]) for r in first} != expected or len(groups) != len(expected):
            raise ValueError("unexpected analog coverage")
        print(len(groups), "pairs,", sum(g["designs"] for g in groups), "designs,",
              sum(bool(g["passing"]) for g in groups), "with a passing size", flush=True)
        groups = list(pool.map(place, groups))
        (out / "ranked.json").write_text(json.dumps(groups, indent=2, allow_nan=False) + "\n")
        for key in (("candidates", "reserve") if args.reserve else ("candidates",)):
            directory = out if key == "candidates" else out / "reserve"
            jobs = [pool.submit(produce, g[key][0], directory, key == "reserve") for g in groups
                    if g[key] and (key == "candidates" or g[key][0]["design"] != g["candidates"][0]["design"])]
            rows = []
            for job in jobs:
                row = job.result()
                rows.append(row)
                print(len(rows), row["pdk"], row["topology"], row["passed"], flush=True)
            if rows:
                pd.DataFrame(rows).to_csv(directory / "index.csv", index=False)
            if not all(r["passed"] for r in rows):
                raise SystemExit(1)


if __name__ == "__main__":
    main()
