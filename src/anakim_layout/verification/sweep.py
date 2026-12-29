"""Exercise all finite layout parameter combinations without retaining millions of GDS files."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
from itertools import islice
import json
import math
from multiprocessing import Pool
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from anakim_layout import build, circuit, cli, layout, reference
from anakim_layout.tech import TECHS
from . import batch, controls, klayout, parameters


def _verify(job):
    name, pdk, offset, inputs, readback_only, fast_lvs, short_wires, refine_wires, out = job
    tech = TECHS[pdk]
    cache = layout.SweepCache()
    deck_cases = []
    blocks = batch.BlockArray()
    totals = Counter()
    digest = sha256()
    failures = []
    with TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        for index, (sizes, released) in enumerate(inputs):
            stem = work / str(index)
            gds = stem.with_suffix(".gds")
            try:
                c = circuit.load(name, pdk, sizes)
                reference.check_instances(c)
                geometry = layout.write_gds(c, tech, gds, cache=cache, short_wires=short_wires,
                                            refine_wires=refine_wires)
                parameters.check_readback(c, tech, gds, geometry)
                totals["generated"] += 1
                digest.update(sha256(gds.read_bytes()).digest())
                if readback_only:
                    continue
                blocks.add(gds)
                if fast_lvs and parameters.fast_lvs_supported(name):
                    from .extraction import check_masks
                    check_masks(tech, gds, c)
                    totals["extracted"] += 1
                    if not released:
                        totals["lvs_clean"] += 1
                        continue
                stem.with_suffix(".cir").write_text(reference.spice(
                    name, sizes, c.ports, tech.length / 1000, fin_pitch_nm=tech.fin_pitch))
                deck_cases.append((stem, c))
            except Exception as exc:
                failures.append(dict(sizes=sizes, error=repr(exc)))
        if not readback_only and blocks.count:
            try:
                array = work / "blocks.gds"
                blocks.write(array)
                drc = klayout.drc(tech, array, work, timeout=1800)
                if drc["clean"]:
                    totals["drc_clean"] += blocks.count
                else:
                    failures.append(dict(drc=drc))
                if deck_cases:
                    results = batch.run_lvs(tech, work, deck_cases)
                    for (_, c), result in zip(deck_cases, results, strict=True):
                        if "resistor_tolerance" in result:
                            totals["stricter_lvs"] += 1
                        if result["clean"]:
                            totals["lvs_clean"] += 1
                        else:
                            failures.append(dict(sizes=c.sizes, lvs=result))
            except Exception as exc:
                failures.append(dict(error=repr(exc)))
        if failures:
            evidence = out / pdk / name / str(offset)
            shutil.copytree(work, evidence, dirs_exist_ok=True)
            (evidence / "failures.json").write_text(json.dumps(dict(inputs=inputs, failures=failures), indent=2))
    return pdk, name, offset, len(inputs), totals, digest.hexdigest(), failures


def _jobs(tree, releases, args, rows):
    for groups in releases:
        for (name, pdk), released in sorted(groups.items()):
            category = tree[name]
            axes = parameters.axes(name, pdk)
            keys = [k for axis in axes for k in axis]
            size = math.prod(map(len, axes.values()))
            if args.released_only:
                planned = len(released)
                choices = (dict(zip(keys, v, strict=True)) for v in sorted(released))
            else:
                planned = math.prod(map(len, parameters.extremes(axes).values())) if args.extremes else size
                choices = parameters.combinations(name, pdk, extremes_only=args.extremes)
            rows[pdk, name] = dict(pdk=pdk, category=category, topology=name, design_ids=sum(map(len, released.values())),
                                   released=len(released), grid=size, planned=planned, tested=0,
                                   generated=0, drc_clean=0, lvs_clean=0)
            # Limit the flat DRC working set for arrays of hundreds of devices.
            devices = len(circuit.graph(name)["instances"])
            width = min(64 if category == "converter" else 256, max(1, 4096 // devices))
            if args.short_wires or args.refine_wires:
                # Spread small grids with many reroutes per sizing over the workers.
                width = min(width, math.ceil(planned / args.jobs))
            offset = 0
            while items := list(islice(choices, width)):
                inputs = [(s, tuple(s.values()) in released) for s in items]
                yield (name, pdk, offset, inputs, args.readback_only, args.fast_lvs,
                       args.short_wires, args.refine_wires, args.out)
                offset += len(items)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new or empty report directory")
    parser.add_argument("--pdk", choices=TECHS)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--topology")
    selection.add_argument("--category", nargs="+", help="sweep all released topologies in one or more circuit classes")
    selection.add_argument("--templates", action="store_true", help="registered flat templates awaiting release")
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--short-wires", action="store_true", help="check the optional wire length refinement")
    parser.add_argument("--refine-wires", action="store_true", help="check the extended wire length search")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--released-only", action="store_true", help="only physical combinations present in the release")
    scope.add_argument("--extremes", action="store_true",
                       help="all combinations of the minimum and maximum of each physical axis")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--readback-only", action="store_true", help="skip DRC and LVS")
    mode.add_argument("--fast-lvs", action="store_true", help="use Python KLayout extraction for extra LDO/op-amp sizes")
    args = parser.parse_args()
    tree, _ = cli.inventory()
    preview = args.templates or args.topology in circuit.pending_templates()
    if preview:
        if args.released_only:
            parser.error("unreleased templates have no released sizes")
        tree = circuit.pending_templates()
        if not tree:
            parser.error("no registered templates awaiting release")
    if args.topology and args.topology not in tree:
        parser.error(f"unknown topology {args.topology}")
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if not args.readback_only and not klayout.available():
        parser.error("KLayout is required for DRC and LVS")
    if args.fast_lvs:
        try:
            import klayout.db as db  # noqa: F401
        except ImportError:
            parser.error("install the sweep extra to use --fast-lvs")
    names = {args.topology} if args.topology else set(tree)
    pdks = {args.pdk} if args.pdk else set(TECHS)
    if args.category:
        names = cli.category_names(parser, tree, args.category, pdks)
    cells = build.template_cells(names, pdks) if preview else circuit.selected_cells(names, pdks)
    if not cells:
        if preview:
            parser.error(f"no template for {args.topology or 'this selection'} on {args.pdk}")
        parser.error(f"no released sizing for {args.topology} on {args.pdk}")
    names = {name for name, _ in cells}
    pdks = {pdk for _, pdk in cells}
    args.out.mkdir(parents=True, exist_ok=True)
    if any(args.out.iterdir()):
        parser.error("choose an empty output directory")
    sources = circuit.source_hashes(tree, names)
    checks = {} if args.readback_only else {p: controls.check(TECHS[p]) for p in sorted(pdks)}
    version = None if args.readback_only else subprocess.check_output([klayout.KLAYOUT, "-v"], text=True).strip()
    rows, errors, extracted = {}, 0, 0
    # Recycle workers periodically to bound the memory held by geometry
    # libraries and caches over millions of different layouts.
    with Pool(args.jobs, maxtasksperchild=32) as pool, (args.out / "batches.jsonl").open("w") as log:
        # Audit each compressed class table once. Run these independent scans in
        # parallel so that small boundary sweeps do not serialize on release I/O.
        if preview:
            releases = [{cell: {} for cell in cells}]
        else:
            categories = sorted({tree[n] for n in names})
            releases = pool.starmap(parameters.release_map, [(cat, pdks, names) for cat in categories], chunksize=1)
        for pdk, name, offset, count, totals, digest, failures in pool.imap_unordered(
                _verify, _jobs(tree, releases, args, rows)):
            row = rows[pdk, name]
            row["tested"] += count
            for key in ("generated", "drc_clean", "lvs_clean"):
                row[key] += totals[key]
            extracted += totals["extracted"]
            errors += len(failures)
            print(json.dumps(dict(pdk=pdk, topology=name, offset=offset, count=count, sha256=digest,
                                  checks=totals, failures=failures)), file=log, flush=True)
            if row["tested"] == row["planned"]:
                print(name, pdk, row["tested"], "tested", flush=True)
    ordered = [rows[k] for k in sorted(rows)]
    for row in ordered:
        row["source_sha256"] = sources[row["topology"]]
    changed = circuit.changed_sources(tree, sources)
    errors += len(changed)
    with (args.out / "index.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=ordered[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(ordered)
    required = ["generated"] if args.readback_only else ["generated", "drc_clean", "lvs_clean"]
    clean = not errors and {(n, p) for p, n in rows} == cells and all(
        row["planned"] == row["tested"] == row[k]
        for row in ordered for k in required)
    summary = dict(clean=clean, errors=errors, checks=required, python_extractions=extracted,
                   tested=sum(r["tested"] for r in ordered), released_only=args.released_only,
                   extremes=args.extremes, klayout=version,
                   design_ids=sum(r["design_ids"] for r in ordered), released=sum(r["released"] for r in ordered),
                   classes={p: sorted({tree[n] for n, process in cells if process == p}) for p in sorted(pdks)},
                   negative_controls=checks, decks={p: klayout.deck_info(TECHS[p]) for p in checks})
    if preview:
        summary["template_preview"] = True
    if args.short_wires or args.refine_wires:
        summary["short_wires"] = True
    if args.refine_wires:
        summary["refine_wires"] = True
    if changed:
        summary["changed_sources"] = changed
        print(f"DUTs changed during the sweep, rerun required for {changed}")
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"{summary['tested']} tested, {errors} errors. See {args.out}")
    return 0 if clean else 1


if __name__ == "__main__":
    raise SystemExit(main())
