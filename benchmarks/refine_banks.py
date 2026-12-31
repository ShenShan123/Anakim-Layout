"""Rebuild the unqualified analog blocks at their exact archived sizes."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import csv
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from anakim_layout import actions, build, circuit, cli, placement, plans
from anakim_layout.tech import TECHS
from anakim_layout.verification import batch, channel, pex


STUDY = Path(__file__).resolve().parents[1] / "docs/analog/qualification"


def metrics(plan, tech):
    ch = plan.channel
    lengths = {net: ch.net_length(net) for net in ch.trunks}
    if sum(lengths.values()) != ch.length:
        raise ValueError("channel length mismatch")
    return dict(area_nm2=placement._routed_area(plan, tech), wire_nm=ch.length,
                signal_nm=sum(x for n, x in lengths.items() if n not in ("VDD", "VSS")),
                input_skew_nm=abs(lengths["IP"] - lengths["IM"]) if {"IP", "IM"} <= ch.labels.keys() else None)


def replay(design, saved, tech, gds):
    """Check the plan against fresh source and process inputs and reproduce the exact masks."""
    inputs = saved["inputs"]
    with TemporaryDirectory() as work:
        block = build._generate(design, Path(work), inputs["common_centroid"], inputs["short_wires"],
                                refine_wires=inputs.get("refine_wires", False), replay=saved)
        if block.gds.read_bytes() != gds.read_bytes():
            raise ValueError(f"changed masks for {gds}")
    plan = plans.realize(block.network, tech, saved["placement"], common_centroid=inputs["common_centroid"])
    channel.check(gds, tech, plan)
    return plan


def compare(row, library, out, *, full=False):
    block = library / row["pdk"] / row["category"] / row["topology"]
    old, c, gds = pex.verified_layout(block)
    tech = TECHS[c.pdk]
    path = block / "plan.json"
    saved = plans.read(path)
    if (old["gds_sha256"] != row["gds_sha256"] or old["design_id"] != (row["design_id"] or None)
            or sha256(path.read_bytes()).hexdigest() != old["plan_sha256"]
            or any(old[k] != row[k] for k in ("pdk", "topology", "category"))):
        raise ValueError(f"archive mismatch for {block}")
    design = circuit.Design(**{k: old[k] for k in ("phase", "category", "topology", "pdk", "design_id",
                                                   "sizes", "corners")})
    seed = replay(design, saved, tech, gds)
    if full:
        new = build.build(design, out, refine_wires=True)
    else:
        refined = placement.refine_banks(c, tech, seed)
        new = build.build(design, out, recipe=plans.recipe(c, refined))
    target = (out / new["report"]).parent
    record, _, child = pex.verified_layout(target)
    after = plans.read(target / "plan.json")
    if not full and saved["inputs"] != after["inputs"]:
        raise ValueError(f"changed bank refinement inputs for {block}")
    result = replay(design, after, tech, child)
    actions.check_requirements(c, tech, after["placement"], record)
    # Compare all device definitions, including arrays nested under a passive.
    masks = batch.BlockArray()
    masks.add(gds)
    masks.add(child)
    if (Counter((m["name"], m["cell"]) for m in old["instances"])
            != Counter((m["name"], m["cell"]) for m in record["instances"])
            or any(old[k] != record[k] for k in ("sizes", "design_id", "source_sha256", "model_revision"))
            or not record["lvs"]["matched"]):
        raise ValueError(f"changed circuit or device cells for {block}")
    before, final = metrics(seed, tech), metrics(result, tech)
    for data, info in ((before, old), (final, record)):
        if data["area_nm2"] != info["width_nm"] * info["height_nm"] or data["wire_nm"] != info["routing_length_nm"]:
            raise ValueError(f"inconsistent geometry for {block}")
    if not full and any(final[k] > v for k, v in before.items() if v is not None):
        raise ValueError(f"bank refinement increased area, wiring or input imbalance for {block}")
    return dict(pdk=c.pdk, category=c.category, topology=c.topology, design_id=design.design_id,
                original_gds_sha256=row["gds_sha256"], gds_sha256=new["gds_sha256"],
                drc_clean=new["drc_clean"], drc_violations=new["drc_violations"], lvs_clean=new["lvs_clean"],
                ports_moved=old["ports_nm"] != record["ports_nm"],
                **{"original_" + k: v for k, v in before.items()}, **final)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True, help="unpacked qualification/blocks.zip")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--full", action="store_true", help="run the entire --refine-wires search at the same sizes")
    parser.add_argument("--jobs", type=int, default=6)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    out = cli.output_root(parser, args.out)
    with (STUDY / "index.csv").open(newline="") as stream:
        cases = [r for r in csv.DictReader(stream) if r["full_pass"] == "False"]
    work = partial(compare, library=args.library, out=out, full=args.full)
    with ProcessPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(work, cases))
    with (out / "index.csv").open("x", newline="") as stream:
        writer = csv.DictWriter(stream, rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(len(rows), "checked,", sum(r["wire_nm"] < r["original_wire_nm"] for r in rows), "shorter")


if __name__ == "__main__":
    main()
