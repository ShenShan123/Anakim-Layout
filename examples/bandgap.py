"""One guided placement choice on the SKY130 emitter-ballast bandgap."""

import argparse
import csv
from pathlib import Path

from anakim_layout.agents import Session, review

DESIGN = "004cf04adea6ce5ff3f0fec49d8a618446eb59c12dbe7a85ffc1340fccc3f400"
PINS = ["VDD", "VSS", "OUT", "SUM", "E1", "E8"]


def optimize(out):
    out.mkdir(parents=True)
    session = Session(out / "worker")
    start = session.request(dict(
        op="start", pdk="sky130", topology="emitter_ballast", design_id=DESIGN, views=[],
        constraints=dict(fixed_ports=PINS, max_area_growth=0),
        corners=["TT", "SS", "FF"], limits={"ref_v": {"min": .27}, "supply_power_w": {"max": 75e-6}},
        objective=[dict(metric="routing_length_nm")],
        budget=dict(trials=1, physical=1, simulations=1, confirmations=1)))
    if start["status"] != "pass":
        raise RuntimeError(f"Check baseline evidence in {session.root}. {start.get('error', start.get('jobs'))}")
    parent = start["best"]
    before = session.inspect(parent, net="OUT", views=[])
    print("Baseline", parent, before["record"]["metrics"])
    print("OUT terminals", before["net"]["terminals"])

    # The agent gets the actual bank ID from this candidate's legal menu.
    edit, = [a for a in before["actions"] if a["action"] == "set_bank" and a["arrangement"] == "adjacent"]
    guide = dict(hypothesis="Place matched branches 2 and 3 together to shorten the connections to RE1 and RE8.",
                 actions=[edit])
    search = session.request(dict(op="search", method="guided", parent=parent, guide=guide, promote=False))
    if search["status"] != "ok" or search["finalist"] == parent:
        raise RuntimeError(f"No qualified improvement. Baseline retained. {search.get('trials', search)}")
    child = search["finalist"]
    comparison = session.compare(parent, child, images=False)
    pins = comparison["movement"]["ports"]
    if comparison["incomparable"] or any(p["before"] != p["after"] for p in pins.values()):
        raise RuntimeError("Changed pins or inconsistent simulation evidence")
    trial = session.inspect(child, views=[])["record"]
    result = session.promote(child, parent)
    if not result.get("promoted"):
        raise RuntimeError(f"Confirmation failed. Inspect {session.root}")
    confirmed = result["record"]
    print("Confirmed", child, confirmed["metrics"])
    print("Verified GDS", session.root / confirmed["physical"]["directory"] / "emitter_ballast.gds")

    rows = []
    for label, record in (("baseline", before["record"]), ("trial", trial), ("confirmed", confirmed)):
        simulation = record["simulation"]
        for corner in start["record"]["simulation"]["corners"]:
            raw = simulation["measurements"][corner]
            rows.append(dict(attempt=label, gds_sha256=record["id"], wire_nm=record["metrics"]["routing_length_nm"],
                             area_um2=record["metrics"]["area_um2"], corner=corner,
                             condition_id=raw["condition_id"], pre_ref_v=raw["pre_ref_v"],
                             post_ref_v=raw["post_ref_v"], post_supply_power_w=raw["post_supply_power_w"],
                             out_ff=raw["post_out_parasitic_ff"], wire_r=raw["wire_r"], wire_c=raw["wire_c"]))
    with (out / "measurements.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    review.export(session, out / "review.html", candidate=child)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new output directory")
    optimize(parser.parse_args().out)
