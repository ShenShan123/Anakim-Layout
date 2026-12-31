"""Build one released sizing or a verified sweep of the Anakim circuit classes."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
import json
from pathlib import Path
import subprocess
from tempfile import mkdtemp

from anakim_layout import build, circuit, plans
from anakim_layout.verification import controls, klayout as verify
from anakim_layout.circuit import ANAKIM, CONFIG
from anakim_layout.tech import TECHS


def inventory():
    """Check every DUT against released graphs or registered pending imports."""
    duts = {(p.parent.name, p.parent.parent.name) for p in (ANAKIM / "circuits").glob("*/*/dut.sp")}
    tree = circuit.topologies()
    known = tree | circuit.pending_templates() | circuit.pending_modules() | circuit.pending_sources()
    if not duts or duts != known.items():
        def describe(entries):
            return f"{len(entries)} {sorted(entries)[:8]}" + (" …" if len(entries) > 8 else "")

        raise ValueError("circuit inventory differs from registered designs: "
                         f"unregistered DUTs {describe(duts - known.items())}, "
                         f"missing DUTs {describe(known.items() - duts)}")
    representatives = json.loads((CONFIG / "representatives.json").read_text())
    categories = set(tree.values())
    if missing := sorted(c for c in categories if tree.get(representatives.get(c)) != c):
        raise ValueError(f"representatives.json lacks valid representatives for {missing}")
    representatives = {c: t for c, t in representatives.items() if c in categories}
    return tree, representatives


def category_names(parser, tree, categories, pdks):
    """Select every released topology in the requested classes on the available processes."""
    if unknown := set(categories) - set(tree.values()):
        parser.error(f"unknown circuit categories {sorted(unknown)}")
    names = {name for name, category in tree.items() if category in categories}
    cells = circuit.selected_cells(names, pdks)
    if missing := set(categories) - {tree[t] for t, _ in cells}:
        parser.error(f"no released sizing for {sorted(missing)} on {sorted(pdks)}")
    return {t for t, _ in cells}


def representative_cells(tree, choices, pdks):
    """Keep the original examples where available and apply process-specific selections."""
    overrides = json.loads((CONFIG / "process_representatives.json").read_text())
    return {(t, p) for t, p in circuit.selected_cells(tree, pdks)
            if t == overrides.get(p, {}).get(tree[t], choices[tree[t]])}


def output_root(parser, path):
    """Reserve a new default run or check an explicitly chosen destination."""
    root = (path or Path("build")).resolve()
    if root.is_relative_to(ANAKIM):
        parser.error("--out must be outside the Anakim dataset")
    if root.exists() and (not root.is_dir() or (path is not None and any(root.iterdir()))):
        parser.error("--out requires a new or empty directory")
    root.mkdir(parents=True, exist_ok=True)
    return root if path is not None else Path(mkdtemp(prefix="layout-", dir=root))


def main():
    parser = argparse.ArgumentParser(prog="anakim-layout", description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--topology", help="build one named topology")
    scope.add_argument("--replay", type=Path, help="rebuild and verify an exact plan.json in a fresh output root")
    scope.add_argument("--category", nargs="+", help="build all released topologies in one or more circuit classes")
    scope.add_argument("--all", action="store_true", help="all released topologies instead of one per class")
    scope.add_argument("--modules", action="store_true", help="released hierarchical systems in the module registries")
    scope.add_argument("--templates", action="store_true", help="preview registered templates awaiting release")
    parser.add_argument("--pdk", choices=TECHS, help="default is all available processes")
    parser.add_argument("--design-id", help="exact release ID, requires --topology and --pdk")
    parser.add_argument("--optimized", action="store_true",
                        help="use the characterized sizing and placement selections where available")
    parser.add_argument("--short-wires", action="store_true",
                        help="try shorter routing on the selected sizes, except for specialized array floorplans")
    parser.add_argument("--refine-wires", action="store_true",
                        help="extend --short-wires with row, port and transistor ordering at no further area cost")
    parser.add_argument("--mirror-only", action="store_true",
                        help="keep each differential input in one strip for a mirrored comparison")
    parser.add_argument("--out", type=Path, help="new or empty directory (default: a fresh directory under build/)")
    parser.add_argument("--jobs", type=int, default=6, help="concurrent KLayout jobs, default 6")
    parser.add_argument("--batch-size", type=int, default=1,
                        help="maximum layouts per shared DRC array, default 1 (individual reports)")
    args = parser.parse_args()
    replay = None
    if args.replay:
        if args.pdk or args.design_id or args.optimized or args.short_wires or args.refine_wires or args.mirror_only:
            parser.error("--replay takes sizing, process and placement options from the saved plan")
        try:
            replay = plans.read(args.replay)
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        data = replay["inputs"]
        args.pdk, args.topology, args.design_id = data["pdk"], data["topology"], data["design_id"]
        if args.pdk not in TECHS:
            parser.error("unknown plan process")
        args.short_wires, args.mirror_only = data["short_wires"], not data["common_centroid"]
        args.refine_wires = data.get("refine_wires", False)
    if args.design_id and not (args.topology and args.pdk):
        parser.error("--design-id requires --topology and --pdk")
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if args.batch_size < 1:
        parser.error("--batch-size must be positive")
    if not verify.available():
        parser.error("KLayout is required. Set KLAYOUT to the executable path.")
    tree, representatives = inventory()
    if args.topology in circuit.pending_modules():
        parser.error(f"{args.topology} is a hierarchical template awaiting release")
    if args.topology in circuit.pending_sources():
        parser.error(f"{args.topology} is a registered source awaiting release")
    preview = args.templates or args.topology in circuit.pending_templates()
    if replay is not None and not preview and not args.design_id:
        parser.error("released plan requires a design ID")
    if preview:
        if args.design_id:
            parser.error("unreleased templates have no design IDs")
        tree = circuit.pending_templates()
        if not tree:
            parser.error("no registered templates awaiting release")
    if args.topology and args.topology not in tree:
        parser.error(f"unknown topology {args.topology}")
    pdks = {args.pdk} if args.pdk else set(TECHS)
    examples = set() if preview else representative_cells(tree, representatives, pdks)
    names = set(tree)
    if args.category:
        names = category_names(parser, tree, args.category, pdks)
    if args.modules:
        names = tree.keys() & circuit.modules().keys()
    if args.topology:
        names = {args.topology}
    if preview:
        cells = build.template_cells(names, pdks)
    elif args.topology or args.category or args.all or args.modules:
        cells = circuit.selected_cells(names, pdks)
    else:
        cells = examples
        available = {(tree[t], p) for t, p in circuit.selected_cells(tree, pdks)}
        if missing := available - {(tree[t], p) for t, p in cells}:
            parser.error(f"no released representative for {sorted(missing)}")
    preferred = {}
    if args.optimized:
        preferred = {k: v for k, v in build.optimized_designs().items() if k in cells}
        if not preferred:
            parser.error("no optimized designs in this selection")
        if args.design_id and args.design_id not in preferred.values():
            parser.error("use --short-wires to refine an ID outside the optimized selection")
    if not cells:
        if preview:
            parser.error(f"no template for {args.topology or 'this selection'} on {args.pdk}")
        parser.error(f"no released sizing for {args.topology} on {args.pdk}")
    names = {name for name, _ in cells}
    pdks = {pdk for _, pdk in cells}
    sources = circuit.source_hashes(tree, names)
    categories = sorted({tree[t] for t in names})
    decks = {p: verify.deck_info(TECHS[p]) for p in sorted(pdks)}
    root = output_root(parser, args.out)
    index = root / "index.csv"
    summary = root / "summary.json"
    version = subprocess.check_output([verify.KLAYOUT, "-v"], text=True).strip()
    selection = args.topology or f"{len(names)} topologies"
    if preview:
        selection += " (template preview, no released sizes)"
    print(f"{version} | {selection} | {', '.join(sorted(pdks))}", flush=True)
    rows, retries = [], {}
    with ProcessPoolExecutor(args.jobs) as pool:
        tests = {} if args.topology else {p: pool.submit(controls.check, TECHS[p]) for p in sorted(pdks)}
        if preview:
            designs = [build.preview(t, p) for t, p in sorted(cells)]
        else:
            groups = [pool.submit(build.select, cat, {t for t in names if tree[t] == cat}, pdks, args.design_id,
                                  preferred=preferred)
                      for cat in categories]
            # Two processes can use different representatives of the same class.
            try:
                designs = [r for group in groups for r in group.result() if (r.topology, r.pdk) in cells]
            except ValueError as exc:
                parser.error(str(exc))
        evidence = {p: test.result() for p, test in tests.items()}
        if evidence:
            print("DRC and LVS negative controls passed", flush=True)
        tasks = [pool.submit(build.build_group, group, root, common_centroid=not args.mirror_only,
                             short_wires=args.short_wires, refine_wires=args.refine_wires,
                             preferred=preferred, replay=replay)
                 for group in build.groups(designs, args.batch_size)]
        for task in as_completed(tasks):
            try:
                results = task.result()
            except ValueError as exc:
                parser.error(str(exc))
            for row in results:
                if retry := row.pop("stricter_lvs"):
                    retries[f"{row['pdk']}/{row['topology']}"] = retry
                row["representative"] = (row["topology"], row["pdk"]) in examples
                rows.append(row)
                print(f"{len(rows):3}/{len(designs)} {row['pdk']} {row['category']}/{row['topology']} "
                      f"{row['area_um2']:.2f} um² DRC={row['drc_clean']} LVS={row['lvs_clean']}", flush=True)
    rows.sort(key=lambda r: (r["pdk"], r["category"], r["topology"]))
    with index.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    passed = [r for r in rows if r["passed"]]
    coverage = {p: sorted({r["category"] for r in passed if r["pdk"] == p}) for p in sorted(pdks)}
    expected = {(p, t, tree[t]) for t, p in cells}
    actual = {(r["pdk"], r["topology"], r["category"]) for r in passed}
    changed = circuit.changed_sources(tree, sources)
    ok = len(rows) == len(expected) and actual == expected and not changed
    areas = {p: round(sum(r["area_um2"] for r in rows if r["pdk"] == p), 6) for p in sorted(pdks)}
    report = dict(klayout=version, layouts=len(rows), passed=len(passed), clean=ok,
                  topologies=len(names), total_area_um2=areas,
                  classes_passed=coverage, decks=decks, negative_controls=evidence)
    if retries:
        report["stricter_lvs"] = dict(sorted(retries.items()))
    if args.batch_size > 1:
        report.update(batch_size=args.batch_size, drc_runs=len(tasks))
    if preferred:
        report["optimized"] = {f"{p}/{n}": design for (n, p), design in preferred.items()}
    if args.short_wires or args.refine_wires:
        report["short_wires"] = True
    if args.refine_wires:
        report["refine_wires"] = True
    if replay is not None:
        report["replay"] = dict(version=replay["version"], gds_sha256=replay["gds_sha256"])
    if preview:
        report["template_preview"] = True
    if changed:
        report["changed_sources"] = changed
        print(f"DUTs changed during the build, rerun required for {changed}")
    summary.write_text(json.dumps(report, indent=2) + "\n")
    print(f"{len(passed)}/{len(rows)} passed. See {index}")
    return 0 if ok else 1
