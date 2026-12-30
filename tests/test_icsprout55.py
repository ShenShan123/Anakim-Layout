"""Check the ICsprout55 release, 1.2 V geometry and external verification records."""

import csv
from hashlib import sha256
import json
from pathlib import Path
import sys

import gdstk
import pytest

from anakim_layout import circuit, cli, layout, plans
from anakim_layout.devices.geometry import to_gdstk
from anakim_layout.devices.passives import capacitors, resistor
from anakim_layout.tech import ICS55, ICS55_REVISION
from anakim_layout.verification import extraction, klayout, parameters
from benchmarks import icsprout55_drc


STUDY = Path(__file__).resolve().parents[1] / "docs/icsprout55"


def read(name):
    with (STUDY / name).open() as stream:
        return list(csv.DictReader(stream))


@pytest.mark.skipif(not klayout.available(), reason="requires KLayout")
def test_published_ota_and_replay(monkeypatch, tmp_path):
    row, = (r for r in read("index.csv") if r["topology"] == "ota_5t")
    original, repeat = tmp_path / "original", tmp_path / "repeat"
    monkeypatch.setattr(sys, "argv", ["anakim-layout", "--pdk", ICS55.name, "--topology", "ota_5t",
                                     "--design-id", row["design_id"], "--out", str(original)])
    assert cli.main() == 0
    report = json.loads((original / row["report"]).read_text())
    assert report["model_revision"] == ICS55_REVISION and report["length_nm"] == 100
    assert report["passed"] and report["lvs"]["matched"] and report["drc"]["violations"] == {}
    assert all(group[2] == 100 for group in report["lvs"]["fingers"])
    path = (original / row["report"]).with_name("plan.json")
    assert plans.read(path)["inputs"]["design_id"] == row["design_id"]
    monkeypatch.setattr(sys, "argv", ["anakim-layout", "--replay", str(path), "--out", str(repeat)])
    assert cli.main() == 0
    data = (original / row["gds"]).read_bytes()
    assert data == (repeat / row["gds"]).read_bytes()
    assert sha256(data).hexdigest() == row["gds_sha256"]


@pytest.mark.parametrize("ohms,blocked", [(20, False), (1000, False), (2000, True), (10_000_000, True)])
def test_poly_strip_ends(ohms, blocked):
    cell = resistor(ICS55, ohms)
    assert abs(cell.info["drawn"] / ohms - 1) <= .01
    masks = to_gdstk(cell, {})
    sab = masks.get_polygons(layer=71, datatype=1)
    assert bool(sab) == blocked
    marks = masks.get_polygons(layer=41, datatype=4)
    assert len(marks) == cell.info["strips"]
    ends = [p.bounding_box() for p in masks.get_polygons(layer=72, datatype=1)]
    gap = .21 if blocked else 0
    assert max(b[1] for _, b in ends if b[1] <= 0) == pytest.approx(-gap)
    assert min(a[1] for a, _ in ends if a[1] > 0) == pytest.approx(cell.info["length"] / 1000 + gap)


def test_isolated_pass_device_body(tmp_path):
    pytest.importorskip("klayout.db")
    c = circuit.load("blk_at_2237", ICS55.name, dict(width=500, mir=200))
    path = tmp_path / "pass.gds"
    layout.write_gds(c, ICS55, path)
    mos, _, _ = extraction.checked_network(ICS55, path, c)
    assert any(kind == "nmos" and bulk == "VOUT1" for kind, _, _, bulk, _, _ in mos)
    lib = gdstk.read_gds(path)
    for cell in lib.cells:
        cell.remove(*(p for p in cell.polygons if (p.layer, p.datatype) == ICS55.layers["dnwell"]))
    lib.write_gds(str(path))
    with pytest.raises(ValueError, match="port names|networks differ"):
        extraction.checked_network(ICS55, path, c)


@pytest.mark.parametrize("ff", [2, 100, 160000])
def test_plate_marker_matches_drawn_overlap(ff):
    cell, = capacitors(ICS55, ff * 1e-15, 1)
    mask = to_gdstk(cell, {})
    m2, m3, mark = (mask.get_polygons(layer=n, datatype=1) for n in (82, 83, 250))
    actual = gdstk.boolean(m2, m3, "and", precision=.001)
    assert not gdstk.boolean(mark, actual, "xor", precision=.001)
    assert len(actual) == cell.info["units"]
    assert all(p.bounding_box()[1][0] - p.bounding_box()[0][0] <= 8.001 for p in actual)
    drawn = sum(p.area() for p in actual) * ICS55.plate["area"]
    assert drawn == pytest.approx(ff * 1e-15, rel=.01, abs=0)


def test_process_coverage_and_evidence(fixed_counts):
    cells = {key for key in fixed_counts if key[1] == ICS55.name}
    layouts = {row["topology"]: row for row in read("index.csv")}
    assert len(cells) == len(layouts) == 46 and set(layouts) == {name for name, _ in cells}
    assert len({row["category"] for row in layouts.values()}) == 42
    assert sum(row["representative"] == "True" for row in layouts.values()) == 42
    for stem, count in (("sizes", 3345), ("extremes", 470)):
        report = json.loads((STUDY / f"{stem}.json").read_text())
        assert report["clean"] and not report["errors"] and report["tested"] == count
        assert report["design_ids"] == 3712 and report["released"] == 3345
        assert report["decks"] == {ICS55.name: klayout.deck_info(ICS55)}
        rows = read(f"{stem}.csv")
        assert sum(int(row["tested"]) for row in rows) == count
        assert {r["topology"] for r in rows} == layouts.keys()
        for row in rows:
            name = row["topology"]
            assert row["tested"] == row["planned"] == row["generated"] == row["drc_clean"] == row["lvs_clean"]
            assert int(row["design_ids"]) == fixed_counts[name, ICS55.name]
            if stem == "extremes":
                assert int(row["tested"]) == sum(1 for _ in parameters.combinations(name, ICS55.name, extremes_only=True))
    upstream = json.loads((STUDY / "calibre.json").read_text())
    assert upstream["source_sha256"] == icsprout55_drc.SHA256 and upstream["rules"] == 673
    assert upstream["passed"] == upstream["layouts"] == len(layouts)
    for name, row in layouts.items():
        assert upstream["blocks"][name] == dict(gds_sha256=row["gds_sha256"], violations={})
    measured = read("measurements.csv")
    analog = {t for t, r in layouts.items() if r["category"] in ("ota", "opamp", "ldo", "bandgap")}
    assert len(measured) == 24 and {(r["topology"], r["corner"]) for r in measured} == {
        (t, c) for t in analog for c in ("TT", "SS", "FF")}
    for r in measured:
        assert all(r[k] == layouts[r["topology"]][k] for k in ("design_id", "gds_sha256"))
        assert float(r["schematic"]) == pytest.approx(float(r["released"]), rel=.001, abs=1e-9)
        assert r["schematic_functional"] == r["extracted_functional"] == "True"


def test_extended_55nm_physical_records(balance55):
    study = STUDY / "extended"
    layouts = {r["topology"]: r for r in read("extended/index.csv")}
    assert len(layouts) == 70 and sum(r["representative"] == "True" for r in layouts.values()) == 42
    upstream = json.loads((study / "calibre.json").read_text())
    assert upstream["source_sha256"] == icsprout55_drc.SHA256 and upstream["rules"] == 673
    for name, r in layouts.items():
        assert r["drc_clean"] == r["lvs_clean"] == r["passed"] == "True"
        assert r["drc_violations"] == "0" and int(r["drc_rules"]) == klayout.RULE_COUNTS[ICS55.name]
        assert upstream["blocks"][name] == dict(gds_sha256=r["gds_sha256"], violations={})
    for stem, tested in (("extremes", 650), ("sizes", 41630)):
        report = json.loads((study / f"{stem}.json").read_text())
        assert report["clean"] and not report["errors"] and report["tested"] == tested
        assert report["design_ids"] == 50655 and report["released"] == 41630
        assert report["decks"] == {ICS55.name: klayout.deck_info(ICS55)}
        rows = read(f"extended/{stem}.csv")
        assert {r["topology"] for r in rows} == layouts.keys()
        assert sum(int(r["tested"]) for r in rows) == tested
        for r in rows:
            assert r["tested"] == r["planned"] == r["generated"] == r["drc_clean"] == r["lvs_clean"]
    if ("ai_rx_coupled", ICS55.name) in circuit.release_cells():
        original = {r["topology"]: int(r["design_ids"]) for r in read("extended/sizes.csv")}
        counts = {n: count for (n, pdk), count in circuit.release_cells().items() if pdk == ICS55.name}
        assert counts == {n: original.get(n, 0) + balance55.get(n, 0) for n in layouts.keys() | balance55.keys()}
        assert parameters.axes("diode_bias", ICS55.name)["width",] == [(n,) for n in range(200, 1001, 10)]
        assert len(parameters.axes("ota_5t", ICS55.name)["inp", "minp"]) == (90 if "ota_5t" in balance55 else 17)
        for name, parent in (("ai_rx_coupled", "ai_receiver"), ("ai_tx_match", "ai_transmitter")):
            assert circuit.scope()[name] == circuit.scope()[parent]
            c = circuit.load(name, ICS55.name, dict(width=800, mir=900, vb=.56))
            assert not any(port.startswith("WL") for port in c.ports)
            assert set(circuit.scope()[name]) <= c.left_out.keys()
