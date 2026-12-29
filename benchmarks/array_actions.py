"""Verify first, middle and last adjacent stage swap choices on large released arrays.

Only the shortest routed trial receives standalone checks and fresh confirmation.
Run .venv/bin/python benchmarks/array_actions.py --out build/array-actions
"""

import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
import json
from pathlib import Path
import subprocess
import time

from anakim_layout import actions, build, circuit, plans
from anakim_layout.tech import TECHS
from anakim_layout.verification import controls, klayout


RELEASE = Path(__file__).resolve().parents[1] / "docs/release/index.csv"
CASES = ("sys_currentdac_gate_80", "sys_flash_edge_128", "sys_gainbank_park_80", "linear_deg_105",
         "sys_powergate_stack_88", "string_tree_7b", "bank_sensorhub_direct_104", "shunt_series_171")


def evaluate(case):
    out, row = case
    name, pdk = row["topology"], row["pdk"]
    tech = TECHS[pdk]
    design, = build.select(row["category"], {name}, {pdk}, row["design_id"])
    network = circuit.load(name, pdk, design.sizes)

    def checked(label, **kwargs):
        root = out / label
        report = build.build(design, root, **kwargs)
        result = json.loads((root / report["report"]).read_text())
        gds = root / report["gds"]
        plan = plans.read(gds.with_name("plan.json"))
        actions.check_requirements(network, tech, plan["placement"], result)
        if not report["passed"] or not result["drc"]["clean"] or not result["lvs"]["clean"]:
            raise ValueError(f"failed standalone checks for {gds}")
        return result, plan, gds

    base, parent, _ = checked("baseline")
    if base["gds_sha256"] != row["gds_sha256"]:
        raise ValueError(f"release drift in {pdk} {name}")
    spec = parent["placement"]
    swaps = [a for a in actions.menu(network, tech, spec) if a["action"] == "swap_stages"]
    trials = []
    for index in (0, len(swaps) // 2, len(swaps) - 1):
        recipe = actions.apply(network, tech, spec, swaps[index])
        length = plans.realize(network, tech, recipe).channel.length
        trials.append((length - base["routing_length_nm"], swaps[index]["stages"], recipe))
    delta, (a, b), best = min(trials, key=lambda t: t[0])
    child, saved, gds = checked("child", recipe=best)
    _, _, replay = checked("confirmation", replay=saved)
    if (gds.read_bytes() != replay.read_bytes() or child["gds_sha256"] == base["gds_sha256"]
            or child["routing_length_nm"] != base["routing_length_nm"] + delta):
        raise ValueError(f"unexpected child or replay for {pdk} {name}")
    area = round(child["area_um2"] - base["area_um2"], 6)
    return dict(pdk=pdk, topology=name, design_id=design.design_id, mos=len(network.mos),
                passives=len(network.passives), ports=len(network.ports), available_swaps=len(swaps),
                first_delta_nm=trials[0][0], middle_delta_nm=trials[1][0], last_delta_nm=trials[2][0],
                swap_a=a, swap_b=b, baseline_wire_nm=base["routing_length_nm"], delta_wire_nm=delta,
                baseline_area_um2=base["area_um2"], delta_area_um2=area,
                drc_rules=child["drc"]["rules"], drc_clean=child["drc"]["clean"], lvs_clean=child["lvs"]["clean"],
                baseline_gds_sha256=base["gds_sha256"], child_gds_sha256=child["gds_sha256"],
                shorter_within_area=delta < 0 and area <= 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.jobs < 1 or any(args.out.iterdir()):
        parser.error("choose a fresh output directory and a positive worker count")
    with RELEASE.open() as stream:
        rows = [r for r in csv.DictReader(stream) if r["topology"] in CASES]
    if sorted((r["pdk"], r["topology"]) for r in rows) != sorted((p, n) for p in TECHS for n in CASES):
        raise ValueError("missing or duplicate released arrays")
    start = time.monotonic()
    tree = circuit.topologies()
    sources = circuit.source_hashes(tree, CASES)
    with ProcessPoolExecutor(args.jobs) as pool:
        checks = dict(zip(TECHS, pool.map(controls.check, TECHS.values()), strict=True))
        records = list(pool.map(evaluate, [(args.out, r) for r in rows]))
    if changed := circuit.changed_sources(tree, sources):
        raise ValueError(f"DUTs changed during array run {changed}")
    with (args.out / "array.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, records[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)
    summary = dict(verified=len(records), shorter_within_area=sum(r["shorter_within_area"] for r in records),
                   seconds=round(time.monotonic() - start, 2), negative_controls=checks,
                   klayout=subprocess.check_output([klayout.KLAYOUT, "-v"], text=True).strip(),
                   decks={k: klayout.deck_info(v) for k, v in TECHS.items()})
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Verified {len(records)} arrays, {summary['shorter_within_area']} shortened within baseline area")


if __name__ == "__main__":
    main()
