"""Build one released sizing or a verified sweep of the Anakim circuit classes."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
import json
from pathlib import Path
import subprocess

from anakim_layout import build, circuit
from anakim_layout.verification import controls, klayout as verify
from anakim_layout.circuit import ANAKIM, CONFIG
from anakim_layout.tech import TECHS


def inventory():
    """Require agreement between the actual DUT tree and the graph releases."""
    duts = {(p.parent.name, p.parent.parent.name) for p in (ANAKIM / "circuits").glob("*/*/dut.sp")}
    tree = circuit.topologies()
    if not duts or duts != tree.items():
        raise ValueError(f"circuit inventory differs from release graphs: "
                         f"only in circuits {sorted(duts - tree.items())}, only in graphs {sorted(tree.items() - duts)}")
    representatives = json.loads((CONFIG / "representatives.json").read_text())
    if set(representatives) != set(tree.values()) or any(tree.get(t) != c for c, t in representatives.items()):
        raise ValueError("representatives.json must cover every circuit class")
    return tree, representatives


def main():
    parser = argparse.ArgumentParser(prog="anakim-layout", description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--topology", help="build one named topology")
    scope.add_argument("--all", action="store_true", help="all topologies instead of one per class")
    parser.add_argument("--pdk", choices=TECHS, help="default is both processes")
    parser.add_argument("--design-id", help="exact release ID, requires --topology and --pdk")
    parser.add_argument("--out", type=Path, default=Path("build"), help="output root for this run")
    parser.add_argument("--jobs", type=int, default=6, help="concurrent KLayout jobs, default 6")
    args = parser.parse_args()
    if args.design_id and not (args.topology and args.pdk):
        parser.error("--design-id requires --topology and --pdk")
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if not verify.available():
        parser.error("KLayout is required. Set KLAYOUT to the executable path.")
    tree, representatives = inventory()
    if args.topology and args.topology not in tree:
        parser.error(f"unknown topology {args.topology}")
    names = set(tree if args.all else representatives.values())
    if args.topology:
        names = {args.topology}
    pdks = {args.pdk} if args.pdk else set(TECHS)
    categories = sorted({tree[t] for t in names})
    decks = {p: verify.deck_info(TECHS[p]) for p in sorted(pdks)}
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=True)
    index = root / "index.csv"
    summary = root / "summary.json"
    for path in (index, summary):
        path.unlink(missing_ok=True)
    version = subprocess.check_output([verify.KLAYOUT, "-v"], text=True).strip()
    selection = args.topology or f"{len(names)} topologies"
    print(f"{version} | {selection} | {', '.join(sorted(pdks))}", flush=True)
    rows = []
    with ProcessPoolExecutor(args.jobs) as pool:
        tests = {} if args.topology else {p: pool.submit(controls.check, TECHS[p]) for p in sorted(pdks)}
        groups = [pool.submit(build.select, cat, {t for t in names if tree[t] == cat}, pdks, args.design_id)
                  for cat in categories]
        designs = [r for group in groups for r in group.result()]
        evidence = {p: test.result() for p, test in tests.items()}
        if evidence:
            print("DRC and LVS negative controls passed", flush=True)
        tasks = [pool.submit(build.build, row, root) for row in designs]
        for task in as_completed(tasks):
            row = task.result()
            row["representative"] = row["topology"] == representatives[row["category"]]
            rows.append(row)
            print(f"{len(rows):3}/{len(tasks)} {row['pdk']} {row['category']}/{row['topology']} "
                  f"{row['area_um2']:.2f} um² DRC={row['drc_clean']} LVS={row['lvs_clean']}", flush=True)
    rows.sort(key=lambda r: (r["pdk"], r["category"], r["topology"]))
    with index.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    passed = [r for r in rows if r["passed"]]
    coverage = {p: sorted({r["category"] for r in passed if r["pdk"] == p}) for p in sorted(pdks)}
    expected = {(p, t, tree[t]) for p in pdks for t in names}
    actual = {(r["pdk"], r["topology"], r["category"]) for r in passed}
    ok = len(rows) == len(expected) and actual == expected
    areas = {p: round(sum(r["area_um2"] for r in rows if r["pdk"] == p), 6) for p in sorted(pdks)}
    summary.write_text(json.dumps(dict(klayout=version, layouts=len(rows), passed=len(passed), clean=ok,
                                       topologies=len(names), total_area_um2=areas,
                                       classes_passed=coverage, decks=decks, negative_controls=evidence), indent=2) + "\n")
    print(f"{len(passed)}/{len(rows)} passed. See {index}")
    return 0 if ok else 1
