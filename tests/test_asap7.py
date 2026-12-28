"""ASAP7 fin counts, masks and LVS evidence at the real process scale."""

import json
import sys

import gdstk
import pytest

from anakim_layout import circuit, cli, layout
from anakim_layout.devices import mos, passives
from anakim_layout.devices.geometry import to_gdstk
from anakim_layout.tech import ASAP7
from anakim_layout.verification import klayout, parameters


def boxes(cell, layer):
    return sorted(tuple(round(v * 1000) for xy in p.bounding_box() for v in xy)
                  for p in cell.get_polygons(layer=layer, datatype=0))


@pytest.mark.parametrize("nfin", [1, 2, 3, 4, 5, 6, 9, 12])
def test_rvt_strip(nfin):
    cell = to_gdstk(mos.transistor(ASAP7, "nmos", nfin, 3), {})
    fins, gates, active = boxes(cell, 2), boxes(cell, 7), boxes(cell, 11)
    assert len(fins) == nfin and len(gates) == 5 and len(active) == 1
    assert all(b - a == 20 for a, _, b, _ in gates)
    assert [a for a, *_ in gates] == [gates[0][0] + i * 54 for i in range(5)]
    assert [(a, b) for _, a, _, b in fins] == [(10 + 27 * i, 17 + 27 * i) for i in range(nfin)]
    assert active[0][3] - active[0][1] == 27 * nfin
    assert len(boxes(cell, 10)) == 2
    assert len(boxes(cell, 88)) == len(boxes(cell, 17)) == 4
    assert len(boxes(cell, 16)) == 1
    assert boxes(cell, 12) and not boxes(cell, 13)
    assert all(x1 - x0 == y1 - y0 == 18 for x0, y0, x1, y1 in boxes(cell, 18))


@pytest.mark.parametrize("nfin", [0, 1.5, 13, 800])
def test_invalid_fin_counts(nfin):
    with pytest.raises(ValueError, match="fin count"):
        mos.transistor(ASAP7, "pmos", nfin, 1)


@pytest.mark.skipif(not klayout.available(), reason="requires KLayout")
def test_exact_release_and_missing_fin(monkeypatch, tmp_path):
    design = "0002d35ecb7c616a4806499241a68a7b7a9ac5dd79c79d3d2a46a8b093e5eb3c"
    monkeypatch.setattr(sys, "argv", ["anakim-layout", "--pdk", "asap7", "--topology", "ota_5t",
                                      "--design-id", design, "--out", str(tmp_path), "--jobs", "1"])
    assert cli.main() == 0
    work = tmp_path / "asap7/ota/ota_5t"
    record = json.loads((work / "result.json").read_text())
    assert record["design_id"] == design and record["passed"]
    assert record["size_unit"] == "fin" and record["length_nm"] == 20
    assert record["lvs"]["bad_fins"] is False
    assert record["lvs"]["fingers"] == [
        ["NMOS", 5, 20, 1], ["NMOS", 12, 20, 14], ["NMOS", 12, 20, 14],
        ["PMOS", 3, 20, 1], ["PMOS", 3, 20, 1]]
    assert any(pair.get("pattern") == "ABBA" for pair in record["symmetry_pairs"])
    assert sum(inst.get("fingers", 0) for inst in record["instances"]) == 31
    ref = (work / "reference.cir").read_text()
    assert ref.count("W=0.3240U NFIN=12 M=14") == 2
    c = circuit.load("ota_5t", "asap7", record["sizes"])
    path = work / record["gds"]
    layout.write_gds(c, ASAP7, tmp_path / "rebuilt.gds")
    assert path.read_bytes() == (tmp_path / "rebuilt.gds").read_bytes()
    lib = gdstk.read_gds(str(path))
    top, = lib.top_level()
    assert {(label.layer, label.texttype) for label in top.labels} == {(20, 2)}
    assert {y % 27 for _, y, _, _ in boxes(top, 2)} == {10}
    assert {x % 54 for x, _, _, _ in boxes(top, 7)} == {17}

    groups = klayout.finger_groups(c, ASAP7)
    changed = klayout.lvs(ASAP7, path, ref.replace("NFIN=12", "NFIN=6"), groups, c.ports, tmp_path)
    assert not changed["clean"] and "NFIN" in changed["error"]
    strip = next(cell for cell in lib.cells if cell.name.startswith("AB_nmos"))
    strip.remove(next(p for p in strip.polygons if p.layer == 2))
    bad = tmp_path / "missing.gds"
    lib.write_gds(str(bad))
    with pytest.raises(ValueError, match="fin count"):
        parameters.check_readback(c, ASAP7, bad, record)
    assert "FIN.CHANNEL" in klayout.drc(ASAP7, bad, tmp_path)["violations"]
    failed = klayout.lvs(ASAP7, bad, ref, groups, c.ports, tmp_path)
    assert not failed["clean"] and failed["bad_fins"] and not failed["error"]


def test_folded_metal_and_plate_models():
    for ohms in (20, 8000, 100_000_000):
        part = passives.resistor(ASAP7, ohms)
        cell = to_gdstk(part, {})
        bodies = cell.get_polygons(layer=250, datatype=2)
        assert len(bodies) == part.info["strips"]
        assert not gdstk.boolean(bodies, cell.get_polygons(layer=19, datatype=0), "not", precision=.001)
        squares = sum((y1 - y0) / (x1 - x0) for (x0, y0), (x1, y1) in (p.bounding_box() for p in bodies))
        assert squares * 1.2 == pytest.approx(ohms, rel=.01)
    part, = passives.capacitors(ASAP7, 100e-15)
    cell = to_gdstk(part, {})
    overlap = gdstk.boolean(cell.get_polygons(layer=20, datatype=0),
                            cell.get_polygons(layer=30, datatype=0), "and", precision=.001)
    assert sum(p.area() for p in overlap) * 0.6484 == pytest.approx(100, rel=.01)
