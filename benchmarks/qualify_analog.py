"""Run every electrical constraint against a physically verified analog library."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
import json
from pathlib import Path
import traceback

from anakim_layout import circuit, cli
from anakim_layout.tech import TECHS
from anakim_layout.verification import families, performance, pex, tools


def check(block, args):
    record = json.loads((block / "result.json").read_text())
    pdk = record["pdk"]
    tech = None
    if pdk in pex.MAGIC_VARIANTS:
        args.extractor = "magic"
        tech = args.magic_tech / (pex.MAGIC_VARIANTS[pdk] + ".tech")
    elif pdk == "icsprout55" and not circuit.load(record["topology"], pdk, record["sizes"]).passives:
        args.extractor = "starrc"
    else:
        args.extractor = "channel_rc"
    return performance.run(block, args, tech)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--magic-tech", type=Path, required=True)
    parser.add_argument("--icsprout55", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=4)
    dc = parser.add_mutually_exclusive_group()
    dc.add_argument("--dc-controls", action="store_true", help="retry difficult op-amp DC range sweeps")
    dc.add_argument("--ngspice-range", action="store_true", help="run Magic op-amp range checks in ngspice")
    parser.add_argument("--topology", nargs="+")
    parser.add_argument("--pdk", nargs="+", choices=TECHS)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    args.out = cli.output_root(parser, args.out)
    args.icsprout55 = args.icsprout55.resolve()
    args.magic = tools.executable("magic")
    args.hspice = tools.executable("hspice")
    args.simulator = "hspice"
    args.corners = tuple(performance.TEMPERATURES)
    args.lumped_supplies = False
    families.dataset()
    args.library = args.library.resolve()
    blocks = sorted(p.parent for p in args.library.glob("*/*/*/result.json")
                    if p.parents[1].name in performance.CATEGORIES
                    and (not args.topology or p.parent.name in args.topology)
                    and (not args.pdk or p.parents[2].name in args.pdk))
    if not blocks:
        parser.error("no layouts")
    if args.topology and set(args.topology) - {b.name for b in blocks}:
        parser.error("missing requested topology")
    if args.pdk and set(args.pdk) - {b.parents[1].name for b in blocks}:
        parser.error("missing requested process")
    if (args.library / "index.csv").is_file():
        with (args.library / "index.csv").open(newline="") as stream:
            expected = [args.library / r["pdk"] / r["category"] / r["topology"]
                        for r in csv.DictReader(stream) if r["category"] in performance.CATEGORIES
                        and (not args.pdk or r["pdk"] in args.pdk)
                        and (not args.topology or r["topology"] in args.topology)]
        if blocks != sorted(expected):
            parser.error("layout reports differ from library index")
    ranked = args.library / "ranked.json"
    if ranked.exists():
        viable = {(d["pdk"], d["topology"]) for g in json.loads(ranked.read_text())
                  if g["passing"] for d in [g["candidates"][0]["design"]]}
        blocks.sort(key=lambda b: (b.parents[1].name, b.name) not in viable)
    passed, errors = 0, {}
    with ProcessPoolExecutor(args.jobs) as pool:
        tests = {pool.submit(check, block, args): block for block in blocks}
        for i, task in enumerate(as_completed(tests), 1):
            block = tests[task]
            name = str(block.relative_to(args.library))
            try:
                result = task.result()
                passed += result["passed"]
                print(i, name, result["passed"], [(r["corner"], len(r["missing"]), len(r["outside"]),
                      list(r["errors"])) for r in result["corners"]], flush=True)
            except Exception as exc:
                errors[name] = str(exc)
                traceback.print_exc()
    summary = dict(pairs=len(blocks), passed=passed, errors=errors)
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(summary)
    if passed != len(blocks):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
