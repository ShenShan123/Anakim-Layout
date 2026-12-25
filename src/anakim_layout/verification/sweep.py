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
from tempfile import TemporaryDirectory

from anakim_layout import circuit, cli, layout, reference
from anakim_layout.tech import TECHS
from . import batch, controls, klayout, parameters


def _verify(job):
    name, pdk, offset, inputs, readback_only, fast_lvs, out = job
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
                geometry = layout.write_gds(c, tech, gds, cache=cache)
                parameters.check_readback(c, tech, gds, geometry)
                totals["generated"] += 1
                digest.update(sha256(gds.read_bytes()).digest())
                if readback_only:
                    continue
                blocks.add(gds)
                if fast_lvs and c.category in ("opamp", "ldo"):
                    from .extraction import check_masks
                    check_masks(tech, gds, c)
                    totals["extracted"] += 1
                    if not released:
                        totals["lvs_clean"] += 1
                        continue
                stem.with_suffix(".cir").write_text(reference.spice(name, sizes, c.ports, tech.length / 1000))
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


def _jobs(tree, names, pdks, args, rows):
    for category in sorted({tree[n] for n in names}):
        groups = parameters.release_map(category, pdks, names)
        for (name, pdk), released in sorted(groups.items()):
            axes = parameters.axes(name, pdk)
            keys = [k for axis in axes for k in axis]
            size = math.prod(map(len, axes.values()))
            rows[pdk, name] = dict(pdk=pdk, category=category, topology=name, design_ids=sum(map(len, released.values())),
                                   released=len(released), grid=size, tested=0, generated=0, drc_clean=0, lvs_clean=0)
            if args.released_only:
                choices = (dict(zip(keys, v, strict=True)) for v in sorted(released))
            else:
                choices = parameters.combinations(name, pdk)
            width = 64 if category == "converter" else 256
            offset = 0
            while items := list(islice(choices, width)):
                inputs = [(s, tuple(s.values()) in released) for s in items]
                yield name, pdk, offset, inputs, args.readback_only, args.fast_lvs, args.out
                offset += len(items)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new or empty report directory")
    parser.add_argument("--pdk", choices=TECHS)
    parser.add_argument("--topology")
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--released-only", action="store_true", help="only physical combinations present in the release")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--readback-only", action="store_true", help="skip DRC and LVS")
    mode.add_argument("--fast-lvs", action="store_true", help="use Python KLayout extraction for extra LDO/op-amp sizes")
    args = parser.parse_args()
    tree, _ = cli.inventory()
    if args.topology and args.topology not in tree:
        parser.error(f"unknown topology {args.topology}")
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if not args.readback_only and not klayout.available():
        parser.error("KLayout is required for DRC and LVS")
    if args.fast_lvs:
        try:
            from . import extraction  # noqa: F401
        except ImportError:
            parser.error("install the sweep extra to use --fast-lvs")
    names = {args.topology} if args.topology else set(tree)
    pdks = {args.pdk} if args.pdk else set(TECHS)
    args.out.mkdir(parents=True, exist_ok=True)
    if any(args.out.iterdir()):
        parser.error("choose an empty output directory")
    checks = {} if args.readback_only else {p: controls.check(TECHS[p]) for p in sorted(pdks)}
    rows, errors, extracted = {}, 0, 0
    # Recycle workers periodically to bound the memory held by geometry
    # libraries and caches over millions of different layouts.
    with Pool(args.jobs, maxtasksperchild=32) as pool, (args.out / "batches.jsonl").open("w") as log:
        for pdk, name, offset, count, totals, digest, failures in pool.imap_unordered(
                _verify, _jobs(tree, names, pdks, args, rows)):
            row = rows[pdk, name]
            row["tested"] += count
            for key in ("generated", "drc_clean", "lvs_clean"):
                row[key] += totals[key]
            extracted += totals["extracted"]
            errors += len(failures)
            print(json.dumps(dict(pdk=pdk, topology=name, offset=offset, count=count, sha256=digest,
                                  checks=totals, failures=failures)), file=log, flush=True)
            if row["tested"] == row["released" if args.released_only else "grid"]:
                print(name, pdk, row["tested"], "tested", flush=True)
    ordered = [rows[k] for k in sorted(rows)]
    with (args.out / "index.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=ordered[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(ordered)
    required = ["generated"] if args.readback_only else ["generated", "drc_clean", "lvs_clean"]
    clean = not errors and len(rows) == len(names) * len(pdks) and all(
        row["released" if args.released_only else "grid"] == row["tested"] == row[k]
        for row in ordered for k in required)
    summary = dict(clean=clean, errors=errors, checks=required, python_extractions=extracted,
                   tested=sum(r["tested"] for r in ordered), released_only=args.released_only,
                   negative_controls=checks, decks={p: klayout.deck_info(TECHS[p]) for p in checks})
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"{summary['tested']} tested, {errors} errors. See {args.out}")
    return 0 if clean else 1


if __name__ == "__main__":
    raise SystemExit(main())
