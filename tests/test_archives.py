"""Cross-check recorded physical and electrical results without a PDK install."""

import csv
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "docs"


def rows(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def test_archived_verification_counts():
    for path in DATA.rglob("*.csv"):
        with path.open(newline="") as stream:
            reader = csv.DictReader(stream)
            flags = {"drc_clean", "lvs_clean", "passed"} & set(reader.fieldnames)
            if not flags:
                continue
            for row in reader:
                expected = row.get("generated", "True")
                assert all(row[key] == expected for key in flags), (path, reader.line_num)
                if "drc_violations" in row:
                    assert row["drc_violations"] == "0", (path, reader.line_num)


def test_area_reductions_match_saved_layouts():
    areas = {(r["pdk"], r["topology"]): float(r["area_um2"]) for r in rows(ROOT / "layouts/index.csv")}
    for row in rows(DATA / "areas.csv"):
        before, after = (float(row[k]) for k in ("before_um2", "after_um2"))
        assert areas.pop((row["pdk"], row["topology"])) == after < before
        assert float(row["reduction_percent"]) == pytest.approx(100 * (1 - after / before), abs=.005)
    assert not areas


def test_stage_swaps_against_release():
    published = {r["design_id"]: r["gds_sha256"] for r in rows(DATA / "release/index.csv")}
    trials = rows(DATA / "agents/array.csv")
    assert len(trials) == len({r["design_id"] for r in trials}) == 32
    for r in trials:
        assert published[r["design_id"]] == r["baseline_gds_sha256"] != r["child_gds_sha256"]
        best = min(int(r[f"{trial}_delta_nm"]) for trial in ("first", "middle", "last"))
        area = float(r["delta_area_um2"])
        assert int(r["delta_wire_nm"]) == best
        if r["topology"] == "sys_flash_edge_128":
            assert area == 0
        assert r["shorter_within_area"] == str(best < 0 and area <= 0)
    assert sum(r["shorter_within_area"] == "True" for r in trials) == 12


def test_pin_movement_and_paired_measurements():
    movement = rows(DATA / "agents/port-movement.csv")
    assert len(movement) == len({(r["pdk"], r["topology"]) for r in movement}) == 357
    same_side = [r for r in movement if not (r["to_west"] or r["to_east"])]
    assert len(same_side) == 270
    assert sum(bool(r["same_edge_dy_nm"]) for r in same_side) == 147

    values = rows(DATA / "agents/port-check.csv")
    assert len(values) == len({(r["layout"], r["corner"], r["max_step_ns"]) for r in values}) == 18
    for corner in ("TT", "SS", "FF"):
        group = [r for r in values if r["corner"] == corner]
        assert len(group) == 6 and len({r["condition_id"] for r in group}) == 1
        assert len({r["gds_sha256"] for r in group}) == 3
        for r in group:
            assert float(r["schematic_span_mv"]) <= 66
            assert (float(r["extracted_span_mv"]) <= 66) == (r["extracted_functionality"] == "functional")
