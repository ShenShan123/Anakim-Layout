"""Select the smallest qualifying analog blocks and archive the full coverage matrix."""

import argparse
from collections import Counter, defaultdict
import csv
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from anakim_layout import circuit, cli, plans
from anakim_layout.tech import TECHS
from anakim_layout.verification import performance, pex, postlayout


def read(path):
    return json.loads(path.read_text())


def candidate(block, path):
    record, c, gds = pex.verified_layout(block)
    if record["design_id"] is None:
        performance.trial_design(record)
    evidence = read(path)
    saved = plans.read(block / "plan.json")
    if (any(evidence[k] != record[k] for k in ("category", "pdk", "topology", "model_revision", "gds_sha256"))
            or evidence.get("design_id", record["design_id"]) != record["design_id"]
            or evidence.get("sizes", c.sizes) != c.sizes or not record["lvs"]["matched"]
            or saved["gds_sha256"] != record["gds_sha256"] or saved["inputs"]["sizes"] != c.sizes
            or record["area_um2"] != record["width_nm"] * record["height_nm"] / 1e6
            or saved["inputs"]["design_id"] != record["design_id"]
            or sha256((block / "plan.json").read_bytes()).hexdigest() != record["plan_sha256"]
            or sha256((circuit.ANAKIM / "configs/performance_limits.csv").read_bytes()).hexdigest()
            != evidence["limits_sha256"] or not (evidence["wire_r"] > 0 and evidence["wire_c"] > 0)):
        raise ValueError(f"mismatched physical or electrical evidence for {path}")
    # Different bias settings can produce identical GDS. Verify the original
    # fixture parameters even for runs with the same layout digest.
    tests = performance._dataset()[0].inputs(circuit.ANAKIM, c.category)
    for corner in performance.TEMPERATURES:
        for test in tests:
            if test == "bandgap_temp" and corner != "TT":
                continue
            deck = (path.parent / f"{corner}_{test}.sp").read_text()
            line, = (s for s in deck.splitlines() if s.startswith(".PARAM rid=1 "))
            params = dict(s.split("=") for s in line.split()[2:])
            if {k: float(v) for k, v in params.items()} != c.sizes:
                raise ValueError(f"mismatched sizing for {path} at {corner}/{test}")
    rows = performance.assess(c.category, evidence["corners"])
    ok = all(r["passed"] for r in rows)
    if evidence["passed"] != ok or rows != evidence["corners"]:
        raise ValueError(f"inconsistent performance result for {path}")
    evidence.update(design_id=record["design_id"], sizes=c.sizes, simulator="hspice")
    index = dict(pdk=c.pdk, category=c.category, topology=c.topology, design_id=record["design_id"],
                 width_nm=record["width_nm"], height_nm=record["height_nm"], area_um2=record["area_um2"],
                 gds_sha256=record["gds_sha256"], drc_clean=True, lvs_clean=True, drc_violations=0,
                 extractor=evidence["extractor"], wire_r=evidence["wire_r"], wire_c=evidence["wire_c"],
                 range_simulator=evidence.get("range_simulator", "hspice") if c.category == "opamp" else "",
                 lumped_nets=evidence.get("lumped_nets", ""),
                 functional_corners=sum(r["functionality"] == "functional" for r in rows),
                 passing_corners=sum(r["passed"] for r in rows),
                 missing=sum(len(r["missing"]) for r in rows), outside=sum(len(r["outside"]) for r in rows),
                 errors=sum(len(r["errors"]) for r in rows), full_pass=ok)
    return index, evidence, gds


def rank(pair):
    row = pair[0]
    return (not row["full_pass"], row["errors"], -row["functional_corners"],
            row["missing"] + row["outside"], -row["passing_corners"], row["area_um2"], row["gds_sha256"])


def report(baseline, runs, out):
    tree = circuit.topologies()
    names = {n for n, k in tree.items() if k in performance.CATEGORIES}
    expected = circuit.selected_cells(names, TECHS)
    summary = read(baseline / "summary.json")
    with (baseline / "index.csv").open(newline="") as stream:
        base = {(r["topology"], r["pdk"]): r for r in csv.DictReader(stream)}
    if (not summary["clean"] or summary["passed"] != len(expected) or base.keys() != expected
            or set(summary["negative_controls"]) != set(TECHS)):
        raise ValueError("incomplete baseline or missing negative controls")
    choices = defaultdict(list)
    for library, results in runs:
        for path in sorted(results.glob("*/*/performance.json")):
            name, pdk = key = path.parent.name, path.parents[1].name
            if key not in expected:
                raise ValueError(f"unknown analog cell {key}")
            choices[key].append(candidate(library / pdk / tree[name] / name, path))
    if expected != choices.keys():
        raise ValueError(f"missing {len(expected - choices.keys())} pairs: {sorted(expected - choices.keys())[:8]}")
    index, corners = [], []
    with ZipFile(out / "blocks.zip", "x", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        root = Path(__file__).resolve().parents[1]
        archive.write(root / "licenses/NOTICE.txt", "licenses/NOTICE.txt")
        archive.write(root / "LICENSE", "licenses/Anakim-Layout.txt")
        archive.write(circuit.ANAKIM / "LICENSE", "licenses/Anakim.txt")
        notices = circuit.ANAKIM / "docs/licenses/benchmarks"
        for path in sorted(notices.rglob("*")):
            if path.is_file() and not path.is_symlink():
                archive.write(path, "licenses/benchmarks/" + path.relative_to(notices).as_posix())
        for key in sorted(choices, key=lambda k: (k[1], tree[k[0]], k[0])):
            row, data, gds = min(choices[key], key=rank)
            prefix = f"{row['pdk']}/{row['category']}/{row['topology']}"
            row.update(baseline_um2=float(base[key]["area_um2"]), gds=f"{prefix}/{gds.name}",
                       report=f"{prefix}/result.json")
            index.append(row)
            for name in (gds.name, "plan.json", "result.json", "reference.cir", "extracted.cir"):
                archive.write(gds.parent / name, f"{prefix}/{name}")
            archive.writestr(f"{prefix}/performance.json", json.dumps(data, indent=2, allow_nan=False) + "\n")
            identity = {k: row[k] for k in ("pdk", "category", "topology", "design_id", "gds_sha256", "extractor")}
            for r in data["corners"]:
                values = {k: v for k, v in r.items() if k not in ("passed", "missing", "outside", "errors")}
                corners.append(dict(**identity, corner_pass=r["passed"], missing=" ".join(r["missing"]),
                                    outside=" ".join(r["outside"]), errors=" ".join(r["errors"]), **values))
    postlayout._csv(out / "index.csv", index)
    postlayout._csv(out / "corners.csv", corners)
    with (circuit.ANAKIM / "configs/performance_limits.csv").open(newline="") as stream:
        limits = [r for r in csv.DictReader(stream) if r["category"] in performance.CATEGORIES]
    postlayout._csv(out / "limits.csv", limits)

    def totals(rows):
        return dict(layouts=len(rows), functional=sum(r["functional_corners"] == 3 for r in rows),
                    full_pass=sum(r["full_pass"] for r in rows), errors=sum(r["errors"] for r in rows),
                    baseline_um2=round(sum(r["baseline_um2"] for r in rows), 6),
                    area_um2=round(sum(r["area_um2"] for r in rows), 6))

    stats = dict(**totals(index), topologies=len(names), physical_pass=len(index), corners=len(corners),
                 rules=Counter(r["category"] for r in limits), klayout=summary["klayout"],
                 negative_controls=summary["negative_controls"],
                 limits_sha256=sha256((circuit.ANAKIM / "configs/performance_limits.csv").read_bytes()).hexdigest())
    for axis in ("pdk", "category", "extractor"):
        stats[axis] = {value: totals([r for r in index if r[axis] == value])
                       for value in sorted({r[axis] for r in index})}
    (out / "summary.json").write_text(json.dumps(stats, indent=2) + "\n")
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--run", nargs=2, metavar=("LIBRARY", "MEASUREMENTS"), action="append",
                        type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    stats = report(args.baseline, args.run, cli.output_root(parser, args.out))
    print(stats["physical_pass"], "physical passes,", stats["full_pass"], "full passes")
    if stats["full_pass"] != stats["layouts"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
