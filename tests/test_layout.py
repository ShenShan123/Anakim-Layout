from dataclasses import replace
import json

import gdstk
import pytest

from anakim_layout import circuit, layout, reference
from anakim_layout.devices import mos, passives
from anakim_layout.devices.geometry import to_gdstk
from anakim_layout.verification import klayout as verify
from anakim_layout.tech import SKY130, TECHS


def test_representatives_cover_actual_dut_tree():
    tree = {p.parent.name: p.parent.parent.name for p in (circuit.ANAKIM / "circuits").glob("*/*/dut.sp")}
    choices = json.loads((circuit.CONFIG / "representatives.json").read_text())
    assert tree == circuit.topologies()
    assert len(choices) == len(set(tree.values())) == 15
    assert all(tree[t] == cat for cat, t in choices.items())


def test_hierarchical_devices_and_external_ports():
    c = circuit.load("flash_3b", "sky130", dict(width=1100, rk=2, slope=10))
    reference.check_instances(c)
    assert len(c.mos) == 14
    assert sum(m.fingers for m in c.mos) == 21
    assert len(c.passives) == 15
    assert set(c.ports) == {"VDD", "VSS"} | {f"{stem}{n}{tail}" for n in range(1, 8)
                                           for stem, tail in (("R", ""), ("T", ""), ("XC", "_RAW"))}
    assert "Xc7.Ecomp" in c.left_out
    c.mos[0] = replace(c.mos[0], fingers=3)
    with pytest.raises(ValueError, match="disagree"):
        reference.check_instances(c)


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_planar_gate_dimensions(tech):
    for kind, width, fingers in (("nmos", 600, 1), ("pmos", 1800, 3), ("nmos", 3000, 32)):
        cell = mos.transistor(tech, kind, width, fingers)
        assert cell.pins["D"].y < cell.pins["S"].y < cell.pins["G"].y
        masks = to_gdstk(cell, {})
        layers = [masks.get_polygons(layer=layer, datatype=dtype)
                  for layer, dtype in (tech.layers["diff"], tech.layers["poly"])]
        gates = gdstk.boolean(*layers, "and", precision=.001)
        assert len(gates) == fingers
        for gate in gates:
            (x0, y0), (x1, y1) = gate.bounding_box()
            assert round((x1 - x0) * 1000) == tech.length
            assert round((y1 - y0) * 1000) == width


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_capacitor_ranges_and_plate_access(tech):
    for ff in (2, 5, 10, 16, 25, 50, 64, 100, 1000, 20000, 160000):
        value = ff * 1e-15
        parts = passives.capacitors(tech, value)
        assert sum(p.info["drawn"] for p in parts) == pytest.approx(value, rel=.01, abs=0)
        for cell in parts:
            if cell.info["style"] != "CMIM":
                continue
            a, b = cell.pins["A"].slots, cell.pins["B"].slots
            assert a and b and set(a).isdisjoint(b)
            unit, x, _, nx, _, dx, _ = cell.arrays[0]
            right = x + (nx - 1) * dx + unit.bounds()[2]
            assert all(x + 200 <= tech.pitch + s * tech.slot <= right - 200 for s in a + b)


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_riser_columns_and_grid(tech, tmp_path):
    c = circuit.load("cmos_driver", tech.name, dict(highw=3000, loww=600))
    reference.check_instances(c)
    assert len(c.mos) == 6 and not c.passives
    assert sum(m.fingers for m in c.mos) == 80
    xs = [x for row in layout.place(c, tech) for _, x, _, _ in row.pins]
    assert len(set(xs)) == len(xs)
    assert all(b - a >= tech.pitch for a, b in zip(sorted(xs), sorted(xs)[1:]))
    path = tmp_path / "test.gds"
    layout.write_gds(c, tech, path)
    lib = gdstk.read_gds(str(path))
    assert lib.precision == 1e-9
    top, = lib.top_level()
    assert {label.text for label in top.labels} == set(c.ports)
    assert all(round(x * 1000) % tech.grid == 0 for p in top.get_polygons() for x in p.points.flat)


@pytest.mark.skipif(not verify.available(), reason="requires the KLayout executable")
@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_shared_lvs_deck(tech, tmp_path):
    """Exercise both layer maps, MOS extraction and the R and C models in KLayout."""
    c = circuit.load("dual_stage", tech.name, dict(width=2000, rtk=8, rlk=16))
    gds = tmp_path / "dual_stage.gds"
    layout.write_gds(c, tech, gds)
    schematic = reference.spice(c.topology, c.sizes, c.ports, tech.length / 1000)
    result = verify.lvs(tech, gds, schematic, verify.finger_groups(c, tech), c.ports, tmp_path)
    assert result["clean"], result
    assert not list(tmp_path.glob("*.lvs"))


def test_reports_cannot_be_reused_on_no_output(tmp_path, monkeypatch):
    for file in ("drc.lyrdb", "lvs.lvsdb", "extracted.cir"):
        (tmp_path / file).write_text("stale output")
    monkeypatch.setattr(verify, "KLAYOUT", "/bin/true")
    gds = tmp_path / "missing.gds"
    drc = verify.drc(SKY130, gds, tmp_path)
    lvs = verify.lvs(SKY130, gds, "", [], [], tmp_path)
    assert drc["error"] and not drc["clean"]
    assert lvs["error"] and not lvs["clean"]
