"""Cross-check recorded physical and electrical results without a PDK install."""

import csv
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from zipfile import ZipFile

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


def limit_failures(r, rules):
    bad, missing = [], []
    for rule in rules:
        name = rule["metric"]
        if rule["pvt"] == "nominal" and r["corner"] != "TT":
            assert not r[name]
            continue
        if not r[name]:
            missing.append(name)
            continue
        value = float(r[name])
        assert isfinite(value)
        if rule["scale"] == "VDD":
            value /= float(r["vdd_v"])
        if rule["value"] == "magnitude":
            value = abs(value)
        if (rule["minimum"] and value < float(rule["minimum"])
                or rule["maximum"] and value > float(rule["maximum"])):
            bad.append(name)
    return bad, missing


def test_analog_blocks_and_all_numerical_limits():
    root = DATA / "analog/qualification"
    index = rows(root / "index.csv")
    summary = json.loads((root / "summary.json").read_text())
    keys = ("pdk", "category", "topology")
    pairs = {tuple(r[k] for k in keys) for r in index}
    assert len(index) == len(pairs) == summary["physical_pass"] == 395
    assert len({k[-1] for k in pairs}) == summary["topologies"] == 165
    assert Counter(p for p, _, _ in pairs) == dict(sky130=162, gf180mcu=69, freepdk45=69, asap7=69, icsprout55=26)
    rules = defaultdict(list)
    for rule in rows(root / "limits.csv"):
        rules[rule["category"]].append(rule)
    assert {k: len(v) for k, v in rules.items()} == dict(ota=20, opamp=21, bandgap=12, ldo=20)
    measured = defaultdict(list)
    for r in rows(root / "corners.csv"):
        measured[tuple(r[k] for k in keys)].append(r)
    assert measured.keys() == pairs
    with ZipFile(root / "blocks.zip") as archive:
        for entry in index:
            key = tuple(entry[k] for k in keys)
            prefix = "/".join(key)
            block = json.loads(archive.read(entry["report"]))
            evidence = json.loads(archive.read(f"{prefix}/performance.json"))
            assert block["passed"] and block["drc"]["clean"] and block["lvs"]["matched"]
            assert not block["drc"]["violations"] and not block["lvs"]["reasons"]
            assert entry["gds_sha256"] == block["gds_sha256"] == evidence["gds_sha256"]
            assert sha256(archive.read(entry["gds"])).hexdigest() == entry["gds_sha256"]
            assert sha256(archive.read(f"{prefix}/plan.json")).hexdigest() == block["plan_sha256"]
            assert block["sizes"] == evidence["sizes"]
            assert block["design_id"] == evidence["design_id"] == (entry["design_id"] or None)
            assert float(entry["area_um2"]) == block["width_nm"] * block["height_nm"] / 1e6
            assert evidence["wire_r"] > 0 and evidence["wire_c"] > 0
            corners = measured[key]
            assert len(corners) == 3 and {r["corner"]: int(r["temperature_c"]) for r in corners} == {
                "TT": 25, "SS": 125, "FF": -40}
            for r, raw in zip(corners, evidence["corners"], strict=True):
                assert raw["corner"] == r["corner"] and r["gds_sha256"] == entry["gds_sha256"]
                bad, missing = limit_failures(r, rules[entry["category"]])
                for rule in rules[entry["category"]]:
                    name = rule["metric"]
                    assert raw[name] == (float(r[name]) if r[name] else None)
                assert missing == r["missing"].split() == raw["missing"]
                assert bad == r["outside"].split() == raw["outside"]
                success = r["functionality"] == "functional" and not (bad or missing or r["errors"])
                assert success == raw["passed"] == (r["corner_pass"] == "True")
            assert evidence["passed"] == (entry["full_pass"] == "True") == all(
                r["corner_pass"] == "True" for r in corners)
    assert summary["full_pass"] == sum(r["full_pass"] == "True" for r in index)
    assert summary["area_um2"] == pytest.approx(sum(float(r["area_um2"]) for r in index))


def test_bank_refinement_evidence_at_fixed_sizes():
    source = DATA / "analog/qualification"
    study = DATA / "analog/banks"

    def key(r):
        return r["pdk"], r["category"], r["topology"], r["design_id"]

    original = {key(r): r for r in rows(source / "index.csv") if r["full_pass"] == "False"}
    hashes = {("archive", k): r["gds_sha256"] for k, r in original.items()}
    for stage, shorter in (("banks", 285), ("full", 307)):
        blocks = rows(study / f"{stage}.csv")
        assert len(blocks) == len(original) == 313 and {key(r) for r in blocks} == original.keys()
        assert sum(int(r["wire_nm"]) < int(r["original_wire_nm"]) for r in blocks) == shorter
        for r in blocks:
            k = key(r)
            assert r["original_gds_sha256"] == original[k]["gds_sha256"]
            assert int(r["original_area_nm2"]) / 1e6 == float(original[k]["area_um2"])
            hashes[stage, k] = r["gds_sha256"]
            if stage == "banks":
                for field in ("area_nm2", "wire_nm", "signal_nm", "input_skew_nm"):
                    if r["original_" + field]:
                        assert int(r[field]) <= int(r["original_" + field])

    rules = defaultdict(list)
    for rule in rows(source / "limits.csv"):
        rules[rule["category"]].append(rule)
    measured = defaultdict(dict)
    for r in rows(study / "corners.csv"):
        stage, k, corner = r["stage"], key(r), r["corner"]
        assert r["gds_sha256"] == ("" if stage == "schematic" else hashes[stage, k])
        assert int(r["temperature_c"]) == {"TT": 25, "SS": 125, "FF": -40}[corner]
        bad, missing = limit_failures(r, rules[r["category"]])
        assert bad == r["outside"].split() and missing == r["missing"].split()
        assert (r["corner_pass"] == "True") == (r["functionality"] == "functional" and not (bad or missing))
        assert corner not in measured[stage, k]
        measured[stage, k][corner] = r
    cases = {k for _, k in measured}
    assert len(cases) == 35 and cases <= original.keys()
    assert set(measured) == {(s, k) for k in cases for s in ("schematic", "archive", "banks", "full")}
    assert all(len(group) == 3 for group in measured.values())
    winners = [k for (s, k), group in measured.items() if s == "full" and all(
        r["corner_pass"] == "True" for r in group.values())]
    winner, = winners
    assert winner[:3] == ("asap7", "opamp", "ag_yan_az")
    block = study.joinpath(*winner[:3])
    result = json.loads((block / "result.json").read_text())
    evidence = json.loads((block / "performance.json").read_text())
    with ZipFile(source / "blocks.zip") as archive:
        old = json.loads(archive.read(original[winner]["report"]))
    assert result["sizes"] == old["sizes"] == evidence["sizes"]
    assert result["design_id"] == old["design_id"] == evidence["design_id"]
    assert result["passed"] and result["drc"]["clean"] and result["lvs"]["matched"]
    assert sha256((block / "plan.json").read_bytes()).hexdigest() == result["plan_sha256"]
    digest = sha256((block / result["gds"]).read_bytes()).hexdigest()
    assert digest == result["gds_sha256"] == evidence["gds_sha256"] == hashes["full", winner]
    assert evidence["passed"] and evidence["extractor"] == "channel_rc"
    for raw in evidence["corners"]:
        r = measured["full", winner][raw["corner"]]
        assert raw["passed"] and not raw["errors"]
        assert all(raw[rule["metric"]] == float(r[rule["metric"]]) for rule in rules["opamp"])
