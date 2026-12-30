"""Compare schematic and extracted circuits at released corners."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
import gzip
import json
import math
import os
from pathlib import Path
import subprocess

from anakim_layout.circuit import ANAKIM
from anakim_layout.tech import TECHS
from . import families, ota, pex, printing, rcnet, spice, tools


SIMULATORS = ("ngspice", "hspice", "spectre")
EXTRACTORS = dict(magic=tuple(pex.MAGIC_VARIANTS), klayout=tuple(TECHS),
                  starrc=("icsprout55",), quantus=("icsprout55",))
CORNERS = ("TT", "SS", "FF")
FULL_FAMILIES = frozenset({
    "adc", "bandgap", "chargepump", "comparator", "converter", "dac", "delay",
    "differential", "filter", "ldo", "mux", "opamp", "sampler", "sensor",
})


def study_entry(row):
    """Reproduce the non-OTA study on the corresponding verified library."""
    return (row["category"] != "ota"
            and (row["category"] in FULL_FAMILIES or row["representative"] == "True"
                 or row["topology"].startswith("bank_") or row["topology"] == "flash_preamp_3b"))


def conditions(records, corners):
    """Read each relevant table once. Never compare to a different released sizing."""
    wanted = {r["design_id"]: r for r in records}
    if len(wanted) != len(records) or not all(wanted):
        raise ValueError("expected distinct released design IDs")
    rows = {}
    tables = {(r["phase"], r["category"]) for r in records}
    for phase, category in sorted(tables):
        path = ANAKIM / "data/releases" / phase / f"{category}.csv.gz"
        with gzip.open(path, "rt", newline="") as stream:
            reader = csv.reader(stream)
            header = next(reader)
            di, ci = header.index("design_id"), header.index("corner")
            for values in reader:
                key = values[di], values[ci]
                if key[0] not in wanted or key[1] not in corners:
                    continue
                row = dict(zip(header, values, strict=True))
                record = wanted[key[0]]
                if (key in rows or category != record["category"]
                        or any(row[k] != record[k] for k in ("pdk", "topology"))
                        or any(float(row[k]) != v for k, v in record["sizes"].items())
                        or row["functionality"] != record["corners"][key[1]]):
                    raise ValueError(f"ambiguous or mismatched released condition {key}")
                rows[key] = row
    if len(rows) != len(wanted) * len(corners):
        raise ValueError("missing release conditions")
    return rows


def compare(row, pre, post):
    """Separate source replay, changes in function and measured performance deltas."""
    result = {k: row[k] for k in ("pdk", "topology", "design_id", "condition_id", "corner",
                                  "temperature_c", "vdd_v")}
    for metric in pre:
        result[f"release_{metric}"] = row.get(metric, "")
        result[f"pre_{metric}"] = pre[metric]
        result[f"post_{metric}"] = post[metric]
        if metric != "functionality":
            a, b = pre[metric], post[metric]
            result[f"delta_{metric}"] = None if a is None or b is None else b - a
    result["reproduced"] = row["functionality"] == pre["functionality"]
    if "gm_s" in pre:
        result["reproduced"] &= math.isclose(pre["gm_s"], float(row["gm_s"]), rel_tol=.001, abs_tol=1e-9)
    result["lost_function"] = pre["functionality"] == "functional" and post["functionality"] != "functional"
    return result


def _lumped_nets(c, ext):
    """Identify nets where Magic's distributed solver can change connectivity."""
    nets = set()
    for line in ext.splitlines():
        fields = line.replace('"', '').split()
        if fields[:3] == ["device", "msubckt", "nfet_03v3"] and fields[9] != "VSS":
            # On GF180 the distributed solver can join an isolated p-well
            # to the common substrate. Keep both at their flat extraction.
            nets.update(("VSS", fields[9]))
        if fields[:3] == ["device", "devres", "sky130_fd_pr__res_generic_l1"]:
            # Some LI terminals retain their original labels after the
            # transistor end has been split into .t segments.
            nets.update(n for n in (fields[12], fields[15]) if n.endswith("#"))
    return sorted(nets)


def prepare(block, tech, args):
    extractor = getattr(args, "extractor", "magic")
    simulator = getattr(args, "simulator", "ngspice")
    record, c, gds = pex.verified_block(block, tech) if extractor == "magic" else pex.verified_layout(block)
    work = args.out / c.pdk / c.topology
    cfg, _ = spice.model_cards(c.pdk, args.corners[0], record["model_revision"], (), simulator,
                               getattr(args, "icsprout55", None))
    if cfg["length_nm"] != record["length_nm"] or cfg["length_nm"] != TECHS[c.pdk].length:
        raise ValueError("wrong model length")
    if extractor == "magic":
        post, probes, stats = _magic(c, cfg, gds, work, tech, args)
    elif extractor == "klayout":
        post, probes, stats = spice.nominal(c, cfg, gds)
    else:
        from . import ics55
        post, probes, stats = ics55.extract(c, cfg, gds, work / "pex", extractor, args.icsprout55)
    stats.update(gds_sha256=record["gds_sha256"], model_revision=record["model_revision"])
    return c, spice.schematic(c, cfg), post, probes, stats


def _magic(c, cfg, gds, work, tech, args):
    flat, top = pex.flatten(gds, work)
    lumped = sorted(set(c.ports) & {"VDD", "VSS"}) if args.lumped_supplies else []
    ext, netlist = pex.run_magic(flat, top, tech, work / "pex", c.ports, magic=args.magic,
                                 full=True, circuit_check=c, lumped=lumped)
    probes = {}
    # With no on-block bulk contact, Magic can leave the global substrate
    # as a capacitance-only node. The test fixture ties this substrate to VSS.
    def checked(netlist, directory):
        if 'substrate "SUB" ' in ext and "SUB" not in c.ports:
            netlist = netlist.replace(" SUB ", " VSS ")
        if any(line.startswith("Error:") for line in (directory / "magic.log").read_text().splitlines()):
            raise ValueError(f"Magic reported errors in {directory / 'magic.log'}")
        return rcnet.adapt(netlist, c, cfg["models"], probes=probes)

    directory = work / "pex"
    try:
        post, stats = checked(netlist, directory)
    except ValueError as error:
        nets = sorted(set(lumped) | set(_lumped_nets(c, ext)))
        if nets == lumped:
            raise
        directory = work / "pex_lumped"
        _, netlist = pex.run_magic(flat, top, tech, directory, c.ports, magic=args.magic,
                                   full=True, circuit_check=c, lumped=nets)
        (directory / "retry.json").write_text(json.dumps(dict(reason=str(error), nets=nets), indent=2) + "\n")
        post, stats = checked(netlist, directory)
        lumped = nets
    if lumped:
        stats["lumped_nets"] = " ".join(lumped)
    log = (directory / "magic.log").read_text().splitlines()
    for label, key in (("Total Nets:", "magic_nets"), ("Nets output:", "distributed_nets")):
        line, = (line for line in log if line.startswith(label))
        stats[key] = int(line.split()[2])
    (directory / "net_map.json").write_text(json.dumps(probes, indent=2) + "\n")
    return post, probes, stats


def run_corner(block, row, args, *, refine_first=False):
    c, pre, post, probes, stats = block
    corner = row["corner"]
    work = args.out / c.pdk / c.topology / corner
    vdd, temp = float(row["vdd_v"]), float(row["temperature_c"])
    copies = 2 if c.category in ("vco", "transmitter") else 1
    widths = tuple(sorted({m.width for m in c.mos})) if copies * stats["fingers"] >= 256 else ()
    simulator = getattr(args, "simulator", "ngspice")
    extractor = getattr(args, "extractor", "magic")
    model_args = (c.pdk, corner, stats["model_revision"], widths, simulator, getattr(args, "icsprout55", None))
    _, cards = spice.model_cards(*model_args)
    if simulator != "ngspice" and c.pdk == "sky130":
        work.mkdir(parents=True)
        include = (work / "models.inc").resolve()
        include.write_text(cards)
        cards = f'.include "{include}"'
    post_cards = spice.model_cards(*model_args, rc=True)[1] if extractor in ("starrc", "quantus") else cards
    if simulator == "ngspice":
        run_ota, run_family, engine = ota.simulate, families.simulate, (args.ngspice,)
    else:
        run_ota, run_family = printing.simulate_ota, printing.simulate_family
        engine = simulator, getattr(args, simulator)
    if c.category == "ota":
        a = run_ota(work / "pre", c, cards, pre, vdd, temp, *engine)
        b = run_ota(work / "post", c, post_cards, post, vdd, temp, *engine)
    else:
        # Keep the comparison paired even if only the second simulation failed.
        finer = refine_first and c.category not in families.dataset()[0].SPAN
        for refine in ((True,) if finer else (False, True)):
            directory = work / "refined" if refine else work
            options = {"refine": refine}
            if (simulator == "ngspice" and extractor == "magic" and c.category == "flash"
                    and c.pdk == "gf180mcu" and stats["fingers"] >= 256
                    and set(c.ports) == {"VIN", "OUT", "VDD", "VSS"}):
                options["guesses"] = directory / "pre" / "guesses.dat"
                stats = dict(stats, seeded_dc=True)
            try:
                a = run_family(directory / "pre", c, cards, pre, {n: n for n in probes},
                               vdd, temp, *engine, **options)
                b = run_family(directory / "post", c, post_cards, post, probes, vdd, temp, *engine, **options)
                break
            except spice.TimestepError:
                if refine:
                    raise
        if refine:
            stats = dict(stats, refined=True)
    result = dict(**compare(row, a, b), simulator=simulator, extractor=extractor, **stats)
    (work / "result.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    return result


def _csv(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(dict.fromkeys(k for r in rows for k in r)), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def report(out, records, corners, results, errors, *, simulator="ngspice", extractor="magic"):
    by_class = defaultdict(list)
    categories = {r["design_id"]: r["category"] for r in records}
    for r in results:
        by_class[categories[r["design_id"]]].append(r)
    multi = len(set(categories.values())) > 1
    if multi:
        keys = ("pdk", "simulator", "extractor", "topology", "design_id", "condition_id", "corner", "temperature_c", "vdd_v",
                "release_functionality", "pre_functionality", "post_functionality", "reproduced", "lost_function",
                "fingers", "strips", "wire_r", "wire_c", "magic_nets", "distributed_nets", "gds_sha256",
                "model_revision", "lumped_nets", "refined", "seeded_dc")
        _csv(out / "results.csv", [dict(category=categories[r["design_id"]], **{k: r.get(k, "") for k in keys})
                                   for r in results])
        for category, rows in by_class.items():
            _csv(out / f"{category}.csv", rows)
    else:
        _csv(out / "results.csv", results)
    summary = dict(simulator=simulator, extractor=extractor, layouts=len(records), comparisons=len(results), corners=corners,
                   reproduced=sum(r["reproduced"] for r in results),
                   pre_functional=sum(r["pre_functionality"] == "functional" for r in results),
                   post_functional=sum(r["post_functionality"] == "functional" for r in results),
                   lost_function=sum(r["lost_function"] for r in results))
    summary["retained_function"] = summary["pre_functional"] - summary["lost_function"]
    if multi:
        summary.update(families=len(by_class),
                       simulated_layouts=len({r["design_id"] for r in results}),
                       missed_comparisons=len(records) * len(corners) - len(results),
                       lumped_layouts=len({r["design_id"] for r in results if r.get("lumped_nets")}),
                       gained_function=sum(r["pre_functionality"] != "functional" and
                                           r["post_functionality"] == "functional" for r in results))
    if errors:
        summary["errors"] = errors
    text = json.dumps(summary, indent=2)
    (out / "summary.json").write_text(text + "\n")
    print(text)
    if (errors or len(records) * len(corners) != len(results)
            or summary["lost_function"] or summary["reproduced"] != len(results)):
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--block", type=Path, help="one verified layout directory with result.json")
    source.add_argument("--library", type=Path, help="select verified entries from a build's index.csv")
    parser.add_argument("--families", nargs="+", help="library circuit classes, default ota or all with --representatives")
    parser.add_argument("--representatives", action="store_true", help="only representative entries in the library")
    parser.add_argument("--family-study", action="store_true", help="repeat the documented non-OTA study")
    parser.add_argument("--lumped-supplies", action="store_true",
                        help="omit VDD and VSS wire resistance for an explicitly reduced comparison")
    parser.add_argument("--refine", action="store_true",
                        help="use a fourfold smaller maximum step for both sides of non-OTA transient comparisons")
    for pdk in pex.MAGIC_VARIANTS:
        parser.add_argument(f"--{pdk}", type=Path, help=f"compiled Magic technology for {pdk}")
    parser.add_argument("--corners", nargs="+", choices=CORNERS, default=CORNERS)
    parser.add_argument("--out", type=Path, required=True, help="new directory for decks, traces and results")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--simulator", choices=SIMULATORS, default="ngspice")
    parser.add_argument("--extractor", choices=EXTRACTORS, default="magic",
                        help="Magic RC (default), nominal KLayout devices, or ICsprout55 RC")
    parser.add_argument("--icsprout55", type=Path, default=os.environ.get("ICS55_ROOT"),
                        help="ICsprout55 v2 PDK for CCI extraction or native Spectre cards")
    for name in ("magic", *SIMULATORS):
        parser.add_argument("--" + name, help=f"path to {name}")
    args = parser.parse_args()
    if args.jobs < 1 or len(set(args.corners)) != len(args.corners):
        parser.error("expected positive jobs and distinct corners")
    if args.extractor != "magic" and args.simulator == "ngspice":
        parser.error("choose --simulator hspice or spectre for this extractor")
    if args.extractor != "magic" and args.lumped_supplies:
        parser.error("--lumped-supplies applies only to Magic")
    if args.extractor in ("starrc", "quantus") and not args.icsprout55:
        parser.error("supply --icsprout55 or ICS55_ROOT for Calibre, StarRC and Quantus inputs")
    if args.icsprout55:
        args.icsprout55 = args.icsprout55.resolve()
    try:
        setattr(args, args.simulator, tools.executable(args.simulator, getattr(args, args.simulator)))
        if args.extractor == "magic":
            args.magic = tools.executable("magic", args.magic)
    except ValueError as exc:
        parser.error(str(exc))
    supported = EXTRACTORS[args.extractor]
    if args.family_study and (args.block or args.families or args.representatives):
        parser.error("--family-study requires --library without other selection filters")
    if args.block:
        if args.families or args.representatives:
            parser.error("--families and --representatives require --library")
        blocks = [args.block]
    else:
        with (args.library / "index.csv").open(newline="") as stream:
            entries = [r for r in csv.DictReader(stream) if not args.representatives or r["representative"] == "True"]
        if unsupported := {r["pdk"] for r in entries} - set(supported):
            print(f"Skipping library processes without {args.extractor} extraction: {sorted(unsupported)}")
            entries = [r for r in entries if r["pdk"] in supported]
            if not entries:
                parser.error(f"no layouts with supported {args.extractor} extraction in this library")
        available = {r["category"] for r in entries}
        if args.family_study:
            entries = [r for r in entries if study_entry(r)]
        selected = set(args.families or (available if args.representatives or args.family_study else ["ota"]))
        if selected - available:
            parser.error(f"missing families in index: {sorted(selected - available)}")
        blocks = sorted((args.library / r["report"]).parent for r in entries if r["category"] in selected)
    records = [json.loads((block / "result.json").read_text()) for block in blocks]
    if not records or len({(r["pdk"], r["topology"]) for r in records}) != len(records):
        parser.error("expected one layout per topology and process")
    if unsupported := {r["pdk"] for r in records} - set(supported):
        parser.error(f"{args.extractor} extraction is unavailable for {sorted(unsupported)}")
    techs = [getattr(args, r["pdk"]) if args.extractor == "magic" else None for r in records]
    if args.extractor == "magic" and not all(t and t.is_file() for t in techs):
        parser.error("supply --sky130 and/or --gf180mcu technology files for the selected layouts")
    if args.out.exists():
        parser.error("--out must be a new directory")
    if any(r["category"] != "ota" for r in records):
        families.dataset()
    if args.extractor == "klayout":
        try:
            import klayout.db
        except ImportError:
            parser.error("install the sweep extra for nominal KLayout extraction")
    args.out.mkdir(parents=True)
    errors, results = {}, []
    with ThreadPoolExecutor(args.jobs) as pool:
        extracted = [pool.submit(prepare, block, tech, args) for block, tech in zip(blocks, techs)]
        rows = conditions(records, args.corners)
        tasks = {}
        for record, task in zip(records, extracted):
            label = f"{record['pdk']}/{record['topology']}"
            try:
                prepared = task.result()
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
                errors[label] = str(error)
                continue
            for corner in args.corners:
                row = rows[record["design_id"], corner]
                tasks[f"{label}/{corner}"] = pool.submit(run_corner, prepared, row, args, refine_first=args.refine)
        for label, task in tasks.items():
            try:
                results.append(task.result())
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
                errors[label] = str(error)
    report(args.out, records, args.corners, results, errors, simulator=args.simulator, extractor=args.extractor)


if __name__ == "__main__":
    main()
