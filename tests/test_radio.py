"""The RF fixtures, independent physical interfaces and matched amplifier branches."""

from collections import Counter
from dataclasses import replace
from hashlib import sha256
from itertools import product
import json
import sys

import pytest

from anakim_layout import circuit, cli, layout, reference
from anakim_layout.matching import match_block
from anakim_layout.tech import SKY130, TECHS
from anakim_layout.verification import families, klayout, parameters, spice, sweep


@pytest.mark.parametrize("name,mos,fingers,resistors,caps,ports", [
    ("ai_csva", 1, 1, 1, 1, 4),
    ("ai_cva", 5, 5, 2, 2, 7),
    ("ai_tsva", 13, 13, 0, 4, 11),
    ("ai_mixer", 6, 24, 2, 2, 9),
    ("ai_lna", 3, 24, 3, 3, 8),
    ("ai_pa", 8, 64, 0, 4, 18),
    ("ai_receiver", 16, 88, 14, 14, 22),
    ("ai_vco", 6, 48, 2, 2, 6),
    ("ai_transmitter", 18, 144, 4, 10, 25),
])
def test_released_radio_blocks(name, mos, fingers, resistors, caps, ports):
    c = circuit.load(name, "sky130", next(parameters.combinations(name, "sky130")))
    reference.check_instances(c)
    assert len(c.mos) == mos and sum(m.fingers for m in c.mos) == fingers
    assert Counter(p.kind for p in c.passives) == Counter(R=resistors, C=caps)
    assert len(c.ports) == ports and not any(n.startswith("WL") for n in c.ports)
    if c.category in ("pa", "transmitter"):
        assert {"CAS", "VSS", *(f"PNET{i}" for i in range(1, 17))} <= set(c.ports)
        assert not set(c.ports) & {"IP", "IM", "OP", "OM", "BG", "PNET17", "PNET22"}
        assert {k for k in c.left_out if k.startswith("K")} == {f"Kp{i}" for i in range(6)}
    elif c.category == "receiver":
        assert {"IP", "IM", "OP", "OM", "LP", "LM", "MNET3", "CNET4"} <= set(c.ports)


@pytest.mark.parametrize("name,bias_resistors", [("ai_lna", {"RL0"}), ("ai_receiver", {"RL0", "RL4"})])
def test_sampled_bias_changes_physical_resistance(name, bias_resistors):
    cat = circuit.graph(name)["class"]
    grid = parameters.axes(name, "sky130")
    values = {r.sizes["vb"] for r in circuit.released(cat, {name}, {"sky130"})}
    assert grid["vb",] == [(v,) for v in sorted(values)] and len(values) == 32
    assert len(parameters.release_map(cat, {"sky130"})[name, "sky130"]) == 32
    assert ("vb",) not in parameters.axes("ai_vco", "sky130")
    for vb in (min(values), max(values)):
        c = circuit.load(name, "sky130", dict(width=600, mir=600, vb=vb))
        assert {p.name for p in c.passives if p.value == 10000 / vb} == bias_resistors


@pytest.mark.parametrize("name,count", [("ai_pa", 6), ("ai_receiver", 22), ("ai_transmitter", 15)])
def test_reflection_through_off_chip_windings(name, count, tmp_path):
    c = circuit.load(name, "sky130", dict(width=900, mir=900, vb=.5))
    gds = tmp_path / "radio.gds"
    geometry = layout.write_gds(c, SKY130, gds)
    parameters.check_readback(c, SKY130, gds, geometry)
    pairs = {(p["left"], p["right"]) for p in geometry["symmetry_pairs"]}
    assert len(pairs) == count
    if name == "ai_receiver":
        assert {("LN3", "LN0"), ("CL3", "CL0"), ("RL4", "RL0")} <= pairs
    else:
        assert {("PN7", "PN5"), ("PN2", "PN0"), ("CDRAIN15", "CDRAIN16")} <= pairs
        changed = replace(c, mos=[replace(m, width=1100) if m.name == "PN7" else m for m in c.mos])
        assert all("PN7" not in (p.left, p.right) for p in match_block(changed))
    if name == "ai_transmitter":
        # The netlist reverses the two terminals of Cv2 relative to Cv3.
        assert [geometry["mim_bottom"][k] for k in ("CV2", "CV3")] == ["VNET1", "VNET2"]


def test_coupling_restored_by_instance_name():
    c = circuit.load("ai_pa", "sky130", dict(width=600, mir=900, vb=.5))
    lines, boundary = families._wrapper(c, ".subckt core\n.ends\nXdut " +
                                       " ".join("0" if n == "VSS" else n for n in c.ports) + " core")
    windings = {line.split()[0] for line in lines if line.startswith("L")}
    assert "KKP5 LLP11 LLP15 0.88" in lines
    assert len(windings) == 16 and not boundary & windings
    for line in lines:
        if line.startswith("K"):
            assert set(line.split()[1:3]) <= windings


def test_invalid_transformer_polarity_rejected(monkeypatch):
    graph = circuit.graph("ai_pa")
    link = graph["instances"]["Kp5"]
    ports = link["terminals"]
    reversed_ports = dict(ports, **{"primary+": ports["primary-"], "primary-": ports["primary+"]})
    monkeypatch.setitem(graph["instances"], "Kp5", dict(link, terminals=reversed_ports))
    with pytest.raises(ValueError, match="winding polarity"):
        circuit.load("ai_pa", "sky130", dict(width=900, mir=600))


@pytest.mark.parametrize("name", ["ai_csva", "ai_cva", "ai_tsva", "ai_mixer", "ai_lna",
                                  "ai_pa", "ai_receiver", "ai_vco", "ai_transmitter"])
def test_radio_deck_binds_original_interface(name):
    pytest.importorskip("pandas")
    c = circuit.load(name, "sky130", dict(width=900, mir=1100, vb=.5, rk=8))
    ref = spice.schematic(c, dict(length_nm=500, models={"nmos": "N", "pmos": "P"}))
    text, _, _, measures = families.deck(c, "", ref, {}, 1.8, 25)
    ports = circuit.graph(name)["ports"]
    calls = [s.split() for s in text.splitlines() if s.startswith("X") and s.endswith(" device")]
    assert all(len(call) == len(ports) + 2 for call in calls)
    assert "$" not in text
    if c.category in ("vco", "transmitter"):
        assert len(calls) == 2
        assert measures["cycles_hi_s"][1:] == ("trig", [80e-9])
    else:
        assert len(calls) == 1 and {"q_as", "q_bs", "i_sup"} <= measures.keys()


def test_category_filter_checks_availability(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["sweep", "--category", "lna", "receiver", "--pdk", "gf180mcu",
                                      "--readback-only", "--out", str(tmp_path)])
    with pytest.raises(SystemExit, match="2"):
        sweep.main()
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(not klayout.available(), reason="requires KLayout")
def test_category_batch_keeps_individual_schematics_and_gds(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["anakim-layout", "--category", "lna", "vco", "--jobs", "1",
                                      "--batch-size", "8", "--out", str(tmp_path)])
    assert cli.main() == 0
    summary = json.loads((tmp_path / "summary.json").read_text())
    processes = ("sky130", "freepdk45", "asap7", "icsprout55")
    assert summary["classes_passed"] == {p: ["lna", "vco"] for p in processes}
    assert summary["passed"] == 8 and summary["drc_runs"] == 4
    for pdk, cat in product(processes, ("lna", "vco")):
        name = "ai_" + cat
        work = tmp_path / pdk / cat / name
        record = json.loads((work / "result.json").read_text())
        directory = tmp_path / record["drc"]["batch"]
        members = json.loads((directory / "members.json").read_text())
        assert members[name]["gds_sha256"] == record["gds_sha256"]
        assert sha256((directory / "blocks.gds").read_bytes()).hexdigest() == record["drc"]["array_sha256"]
        assert (directory / "drc.lyrdb").is_file()
        for path in ("extracted.cir", "reference.cir"):
            assert f".SUBCKT {name.upper()} " in (work / path).read_text()
        assert (work / "lvs.lvsdb").read_text().startswith("#%lvsdb-klayout")
        c = circuit.load(name, pdk, record["sizes"])
        other = tmp_path / f"{name}.gds"
        layout.write_gds(c, TECHS[pdk], other)
        assert other.read_bytes() == (work / record["gds"]).read_bytes()
