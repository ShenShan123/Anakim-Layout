"""Compare mirrored and common-centroid layouts with KLayout checks and Magic PEX."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from anakim_layout import circuit, reference
from anakim_layout.tech import SKY130, GF180
from anakim_layout.verification import klayout, pex
from benchmarks import compare_align as bench


def cases(library):
    for case in bench.cases(library, ("ota_5t", "source_degenerated")):
        if case[0] in ("nf4", "release"):
            yield case
    # Equal four-finger input dimensions from the pilot grid on each process.
    for tech, width, mirror, tail in ((SKY130, 3000, 1400, 2300), (GF180, 3400, 1600, 2600)):
        sizes = dict(inp=width, minp=4, mir=mirror, mmir=1, tail=tail, mtail=1)
        for name in (*bench.OTAS, "source_degenerated"):
            yield "grid", name, None, sizes, tech


def mismatch(a, b):
    return round(200 * abs(a - b) / (a + b), 4)


def compare(case, args):
    cohort, name, design_id, sizes, tech = case
    directory = args.out / tech.name
    c = circuit.load(name, tech.name, sizes)
    fingers = sum(m.fingers for m in c.mos)
    inputs = {n: sum(m.fingers for m in c.mos if m.g == n) for n in ("IP", "IM")}
    tech_file = args.sky130 if tech.name == SKY130.name else args.gf180mcu
    ref = reference.spice(name, sizes, c.ports, tech.length / 1000)
    rows = []
    for variant in ("mirror", "centroid", "align"):
        if variant == "align":
            if cohort != "nf4" or not args.align_run:
                continue
            gds = args.align_run / cohort / name / "align" / f"{name.upper()}_0.gds"
            root = directory / variant / cohort / name
        else:
            root = bench.prepare(case, directory / variant, common_centroid=variant == "centroid")
            gds = root / "anakim" / f"{name}.gds"
        work = root / "checks"
        metrics = bench.measure(gds, c, tech, ref, work, True)
        if not metrics["lvs"] or (variant != "align" and not metrics["drc"]):
            raise ValueError(f"verification failed in {work}")
        if variant == "centroid" and metrics["centroid_distance_um"] != 0:
            raise ValueError(f"non-coincident gate centroids in {gds}")
        rc = pex.extract(work / "flat.gds", name.upper(), tech_file, root / "pex", inputs, fingers,
                         magic=args.magic)
        row = dict(pdk=tech.name, cohort=cohort, topology=name, variant=variant, design_id=design_id,
                   length_nm=tech.length, input_width_nm=sizes["inp"], input_nf=inputs["IP"], **metrics)
        for key, label in (("cap_ff", "c"), ("mean_r_ohm", "r")):
            a, b = rc["IP"][key], rc["IM"][key]
            row["ip_" + key] = round(a, 6)
            row["im_" + key] = round(b, 6)
            row[label + "_mismatch_pct"] = mismatch(a, b)
        rows.append(row)
    print(tech.name, cohort, name, "verified", flush=True)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True, help="verified --all run")
    parser.add_argument("--align-run", type=Path, help="optional output of compare_align.py")
    parser.add_argument("--magic", default="magic", help="Magic executable")
    parser.add_argument("--sky130", type=Path, required=True, help="path to sky130A.tech")
    parser.add_argument("--gf180mcu", type=Path, required=True, help="path to gf180mcuC.tech")
    parser.add_argument("--out", type=Path, required=True, help="fresh benchmark directory")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    tasks = list(cases(args.library))
    rows = []
    # Only the ALIGN-controlled comparison needs extra upper metal supply labels.
    for controls in (False, True):
        subset = [case for case in tasks if (case[0] == "nf4") == controls]
        deck = bench.label_deck(args.out) if controls else klayout.LVS_DECK
        with patch.object(klayout, "LVS_DECK", deck), ThreadPoolExecutor(args.jobs) as pool:
            results = pool.map(lambda case: compare(case, args), subset)
            rows.extend(row for group in results for row in group)
    bench.report(args.out, rows)


if __name__ == "__main__":
    main()
