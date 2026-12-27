"""FreePDK45 stream layers, released sizing and physical passive models."""

import json
import sys

import gdstk
import pytest

from anakim_layout import circuit, cli, layout
from anakim_layout.devices import passives
from anakim_layout.devices.geometry import to_gdstk
from anakim_layout.tech import FREEPDK45
from anakim_layout.verification import klayout, pex


@pytest.mark.skipif(not klayout.available(), reason="requires KLayout")
def test_released_vtg_ota(monkeypatch, tmp_path):
    design = "037cdbe12be96260ef456ad780da0392c7b54d294d5cc9aa498de90a8a6fee48"
    monkeypatch.setattr(sys, "argv", ["anakim-layout", "--pdk", "freepdk45", "--topology", "ota_5t",
                                      "--design-id", design, "--jobs", "1", "--out", str(tmp_path)])
    assert cli.main() == 0
    work = tmp_path / "freepdk45/ota/ota_5t"
    result = json.loads((work / "result.json").read_text())
    model = json.loads((circuit.ANAKIM / "data/releases/phase1/models.json").read_text())["freepdk45"]
    assert result["design_id"] == design and result["model_revision"] == model["revision"]
    assert result["passed"] and result["length_nm"] == model["length_nm"] == 100
    assert result["lvs"]["fingers"] == [
        ["NMOS", 800, 100, 4], ["NMOS", 800, 100, 6], ["NMOS", 800, 100, 6],
        ["PMOS", 150, 100, 1], ["PMOS", 150, 100, 1]]
    assert any(pair.get("pattern") == "ABBA" for pair in result["symmetry_pairs"])
    gds = work / result["gds"]
    c = circuit.load("ota_5t", FREEPDK45.name, result["sizes"])
    layout.write_gds(c, FREEPDK45, tmp_path / "rebuilt.gds")
    assert (tmp_path / "rebuilt.gds").read_bytes() == gds.read_bytes()
    lib = gdstk.read_gds(str(gds))
    top, = lib.top_level()
    assert {(label.layer, label.texttype) for label in top.labels} == {(13, 0)}
    assert {label.text for label in top.labels} == {"VDD", "VSS", "IP", "IM", "BIAS", "OUT"}
    assert {(p.layer, p.datatype) for p in top.get_polygons()} == {
        (n, 0) for n in (1, 2, 3, 4, 5, 6, 9, 10, 11, 12, 13, 14, 15)}
    for layer, side in ((10, 65), (12, 65), (14, 70)):
        for cut in top.get_polygons(layer=layer, datatype=0):
            (x, y), (xx, yy) = cut.bounding_box()
            assert round((xx - x) * 1000) == round((yy - y) * 1000) == side
    with pytest.raises(ValueError, match="Magic extraction is unavailable"):
        pex.verified_block(work, tmp_path / "unrelated.tech")
    # Removing the VTG mask must invalidate both device recognition and DRC.
    for cell in lib.cells:
        cell.remove(*(p for p in cell.polygons if p.layer == 6))
    bad = tmp_path / "missing_vtg.gds"
    lib.write_gds(str(bad))
    assert "VT.1" in klayout.drc(FREEPDK45, bad, tmp_path)["violations"]
    failed = klayout.lvs(FREEPDK45, bad, (work / "reference.cir").read_text(),
                         result["lvs"]["fingers"], result["lvs"]["pins"], tmp_path)
    assert not failed["clean"] and not failed["error"] and not failed["fingers"]


@pytest.mark.parametrize("ohms", [20, 100, 2000, 100_000_000])
def test_folded_poly_geometry(ohms):
    cell = to_gdstk(passives.resistor(FREEPDK45, ohms), {})
    bodies = cell.get_polygons(layer=250, datatype=2)
    strips = cell.get_polygons(layer=9, datatype=0)
    contacts = cell.get_polygons(layer=10, datatype=0)
    assert len(bodies) == len(strips) and len(bodies) % 2 == 0
    count, remainder = divmod(len(contacts), 2 * len(strips))
    assert count and not remainder
    (x, y), (xx, yy) = strips[0].bounding_box()
    ends = sorted(c.bounding_box() for c in contacts if x < c.points[:, 0].mean() < xx)
    assert len(ends) == 2 * count
    length = ends[-1][0][1] - ends[0][1][1]
    assert length < yy - y
    drawn = len(strips) * (7.8 * length / (xx - x) + 16 / count)
    assert drawn == pytest.approx(ohms, rel=.01)


@pytest.mark.parametrize("ff", [2, 100, 160_000])
def test_intermetal_capacitor_overlap_and_access(ff):
    part, = passives.capacitors(FREEPDK45, ff * 1e-15)
    assert part.info["style"] == "CPLT"
    cell = to_gdstk(part, {})
    lower, = cell.get_polygons(layer=13, datatype=0)
    upper, = cell.get_polygons(layer=15, datatype=0)
    marker, = cell.get_polygons(layer=250, datatype=1)
    overlap = gdstk.boolean(lower, upper, "and", precision=.001)
    assert not gdstk.boolean(overlap, marker, "xor", precision=.001)
    assert marker.area() * 0.18446 == pytest.approx(ff, rel=.01)
    a, b = part.pins["A"], part.pins["B"]
    assert a.via and not b.via
    cx = FREEPDK45.pitch + a.slots[0] * FREEPDK45.slot
    assert lower.contain((cx / 1000, a.y / 1000))
    assert round(1000 * upper.bounding_box()[0][0]) - cx - FREEPDK45.riser // 2 >= 1500


def test_unreleased_process_pair_is_rejected(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(klayout, "available", lambda: True)
    monkeypatch.setattr(sys, "argv", ["anakim-layout", "--pdk", "freepdk45", "--topology", "sky_at_0772",
                                      "--out", str(tmp_path)])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert "no released sizing" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())
