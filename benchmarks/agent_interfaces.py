"""Screen pairs of verified short-wire and refined GDS files against selective locks."""

import argparse
import csv
from pathlib import Path

from anakim_layout import plans
from anakim_layout.agents import interface, media
from anakim_layout.agents.store import file_hash, read
from anakim_layout.tech import TECHS


def library(root):
    report = read(root / "summary.json")
    with (root / "index.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    indexed = {(row["pdk"], row["topology"], row["design_id"]): row for row in rows}
    if not report["clean"] or report["passed"] != len(indexed) or len(indexed) != len(rows):
        raise ValueError(f"incomplete or duplicate layouts in {root}")
    return indexed


def measured(root, row, refined):
    report = read(root / row["report"])
    gds = root / row["gds"]
    path = gds.with_name("plan.json")
    plan = plans.read(path)
    if (any(row[k] != report[k] or row[k] != plan["inputs"][k] for k in ("pdk", "topology", "design_id", "category"))
            or row["passed"] != "True" or not report["passed"] or not report["drc"]["clean"]
            or report["drc"]["violations"] or not report["lvs"]["clean"] or not report["lvs"]["matched"]
            or report["gds_sha256"] != row["gds_sha256"] or file_hash(path) != report["plan_sha256"]
            or not plan["inputs"]["short_wires"] or plan["inputs"].get("refine_wires", False) != refined):
        raise ValueError(f"missing or inconsistent physical evidence for {path}")
    frame = media.Frame(row["gds_sha256"], gds, TECHS[row["pdk"]], plan, report)
    return interface.measure(media.Scene(frame)), report["routing_length_nm"]


def compare(short, refined):
    a, b = library(short), library(refined)
    if a.keys() != b.keys():
        raise ValueError("expected exactly the same released designs in both libraries")
    for key, row in a.items():
        before, old = measured(short, row, False)
        after, new = measured(refined, b[key], True)
        changes = interface.compare(before, after)
        moved = [n for n, r in changes["ports"].items() if r["before"] != r["after"]]
        sides = [n for n in moved if before["ports"][n]["side"] != after["ports"][n]["side"]]
        yield dict(pdk=key[0], category=row["category"], topology=key[1], design_id=key[2],
                   short_gds_sha256=row["gds_sha256"], refine_gds_sha256=b[key]["gds_sha256"],
                   short_wire_nm=old, refine_wire_nm=new, ports=len(before["ports"]), groups=len(before["groups"]),
                   side_changes=len(sides), moved_ports=" ".join(moved), changed_groups=len(changes["groups"]),
                   has_out="OUT" in before["ports"], outline_changed=any(changes["outline"]["delta_nm"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair", type=Path, nargs=2, action="append", required=True, metavar=("SHORT", "REFINED"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rows = [r for roots in args.pair for r in compare(*roots)]
    with args.out.open("x", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    for pdk in sorted({r["pdk"] for r in rows}):
        cases = [r for r in rows if r["pdk"] == pdk]
        wins = [r for r in cases if r["short_wire_nm"] > r["refine_wire_nm"]]
        out = [r for r in wins if r["has_out"]]
        print(pdk, dict(pairs=len(cases), shorter=len(wins), shorter_with_out=len(out),
                        out_fixed=sum("OUT" not in r["moved_ports"].split() for r in out),
                        all_ports_fixed=sum(not r["moved_ports"] for r in wins),
                        all_groups_fixed=sum(not r["changed_groups"] for r in wins)))


if __name__ == "__main__":
    main()
