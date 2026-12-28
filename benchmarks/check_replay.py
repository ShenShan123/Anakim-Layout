"""Compare a fresh representative or full build and its plan replays to the release."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
from hashlib import sha256
import json
from pathlib import Path

from anakim_layout import build, circuit, plans


RELEASE = Path(__file__).resolve().parents[1] / "docs/release/index.csv"


def check(case):
    library, out, row = case
    block = library / row["report"]
    result = json.loads(block.read_text())
    path = block.with_name("plan.json")
    saved = plans.read(path)
    original = library / row["gds"]
    if (not result["passed"] or not result["drc"]["clean"] or not result["lvs"]["clean"]
            or result["design_id"] != row["design_id"] or result["gds_sha256"] != row["gds_sha256"]
            or sha256(original.read_bytes()).hexdigest() != row["gds_sha256"]
            or sha256(path.read_bytes()).hexdigest() != result["plan_sha256"]):
        raise ValueError(f"inconsistent source artifacts for {block}")
    design = circuit.Design(result["phase"], row["category"], row["topology"], row["pdk"],
                            row["design_id"], result["sizes"])
    # Rebuild the independent reference and run GDS readback on the replay.
    replay = build._generate(design, out, True, False, replay=saved)
    if replay.gds.read_bytes() != original.read_bytes() or replay.record["plan_sha256"] != result["plan_sha256"]:
        raise ValueError(f"replay differs for {block}")
    return replay.record["gds_sha256"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True, help="fresh output of the default or --all run")
    parser.add_argument("--out", type=Path, required=True, help="empty directory for the replayed GDS and plan files")
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--all", action="store_true", help="check the complete release")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    args.out.mkdir(parents=True, exist_ok=True)
    if any(args.out.iterdir()):
        parser.error("choose an empty output directory")
    summary = json.loads((args.library / "summary.json").read_text())
    with RELEASE.open() as stream:
        expected = [r for r in csv.DictReader(stream) if args.all or r["representative"] == "True"]
    with (args.library / "index.csv").open() as stream:
        actual = list(csv.DictReader(stream))
    if (actual != expected or not summary["clean"] or summary["passed"] != len(expected)
            or set(summary["negative_controls"]) != {r["pdk"] for r in expected}):
        raise ValueError("expected a clean sweep matching the release index and process coverage")
    with ProcessPoolExecutor(args.jobs) as pool:
        hashes = list(pool.map(check, ((args.library, args.out, row) for row in expected)))
    if hashes != [row["gds_sha256"] for row in expected]:
        raise ValueError("replay hashes differ from release")
    print(f"{len(hashes)} plans replayed with identical GDS bytes and plan records")


if __name__ == "__main__":
    main()
