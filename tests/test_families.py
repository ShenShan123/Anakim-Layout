"""Regression tests for multi-family extraction and measurement."""

import csv
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from anakim_layout.circuit import Circuit, Mos, Passive, load
from anakim_layout.verification import families, pex, postlayout, rcnet, spice


DOCS = Path(__file__).resolve().parents[1] / "docs"
CORE = Circuit("example", "comparator", "gf180mcu", {},
               mos=[Mos("M1", "nmos", "OUT", "IP", "VSS", "VSS", 800, 1)],
               ports=["IP", "OUT", "VSS"])


def test_nonuniform_measurements():
    x, y = np.array([0., 1., 4.]), np.array([0., 2., 2.])
    assert families.measure(x, y, "find", [.25]) == .5
    assert families.measure(x, y, "min", [.5, 3]) == 1
    assert families.measure(x, y, "max", [.5, 3]) == 2
    assert families.measure(x, y, "avg", [.5, 3]) == pytest.approx(1.9)
    assert families.measure(x, y, "rms", [0., 4.]) == pytest.approx(np.sqrt(3.5))
    with pytest.raises(ValueError, match="outside"):
        families.measure(x, y, "find", [5.])


def test_probe_at_boundary_and_inside_core():
    assert families._probe("par('v(out)*v(refac)')", CORE, {}, set()) == "v(out)*v(refac)"
    expr = "v(Xdut.tail)"
    assert families._probe(expr, CORE, {"TAIL": "a_13.t2"}, set()) == "v(xdut.xcore.a_13.t2)"
    assert families._probe(expr, CORE, {"TAIL": "TAIL"}, set()) == "v(xdut.xcore.tail)"
    assert families._probe(expr, CORE, {}, {"TAIL"}) == "v(xdut.tail)"
    with pytest.raises(ValueError, match="internal probe"):
        families._probe(expr, CORE, {}, set())
    assert families._behavior("Etest x y vol='v(in) + 1'") == "BEtest x y V=v(in) + 1"


def test_hierarchical_flash_buffers_sense_their_own_ladder_taps():
    c = load("sys_flash_edge_16", "sky130", dict(width=900, mir=2300, rk=12))
    pins = " ".join("0" if pin == "VSS" else pin for pin in c.ports)
    lines, _ = families._wrapper(c, f".subckt test\n.ends\nXdut {pins} test")
    for i in range(16):
        ref = f"REF{i}" if i else "VSS"
        assert f"EXEDGE{i}_EBUFFER XEDGE{i}_DRIVE VSS {ref} VSS 1" in lines


def test_schematic_and_post_retry_together(tmp_path, monkeypatch):
    row = dict(pdk=CORE.pdk, topology=CORE.topology, design_id="d", condition_id="c",
               functionality="functional", corner="TT", temperature_c=25, vdd_v=3.3)
    stats = dict(fingers=1, model_revision="revision")
    monkeypatch.setattr(spice, "model_cards", lambda *args: (None, ""))
    calls = []

    def simulate(work, c, cards, dut, probes, vdd, temp, ngspice, *, refine):
        work.mkdir(parents=True)
        calls.append((dut, probes["TAIL"], refine))
        if dut == "post" and not refine:
            raise spice.TimestepError("timestep too small")
        return dict(functionality="functional")

    monkeypatch.setattr(families, "simulate", simulate)
    result = postlayout.run_corner((CORE, "pre", "post", {"TAIL": "tap.t3"}, stats),
                                  row, SimpleNamespace(out=tmp_path, ngspice="ngspice"))
    assert result["refined"] and "refined" not in stats
    assert calls == [(dut, node, refined) for refined in (False, True)
                     for dut, node in [("pre", "TAIL"), ("post", "tap.t3")]]


@pytest.mark.parametrize("category,expected", [("comparator", True), ("flash", False)])
def test_forced_refinement_only_changes_transient_pairs(tmp_path, monkeypatch, category, expected):
    core = replace(CORE, category=category)
    row = dict(pdk=core.pdk, topology=core.topology, design_id="d", condition_id="c",
               functionality="functional", corner="SS", temperature_c=125, vdd_v=3.3)
    monkeypatch.setattr(families, "dataset", lambda: (SimpleNamespace(SPAN={"flash"}),))
    monkeypatch.setattr(spice, "model_cards", lambda *args: (None, ""))
    calls = []

    def simulate(work, c, cards, dut, *args, refine):
        work.mkdir(parents=True)
        calls.append((dut, refine))
        return dict(functionality="functional")

    monkeypatch.setattr(families, "simulate", simulate)
    stats = dict(fingers=1, model_revision="revision")
    result = postlayout.run_corner((core, "pre", "post", {}, stats), row,
                                   SimpleNamespace(out=tmp_path, ngspice="ngspice"), refine_first=True)
    assert calls == [("pre", expected), ("post", expected)]
    assert result.get("refined", False) is expected


def test_dc_elimination_preserves_device_terminals_and_parallel_paths():
    net = """.subckt flat A B
X1 T A B B model
R0 A mid 10
R1 B mid 10
R2 T mid 10
R3 A B 30
C1 mid B 2f
.ends
Xdut A B flat"""
    reduced = rcnet.dc_network(net).splitlines()
    assert reduced[1] == "X1 T A B B model" and reduced[-1] == "Xdut A B flat"
    assert len(reduced) == 7
    values = {(a, b): float(v) for _, a, b, v in (s.split() for s in reduced if s.startswith("R"))}
    assert values == pytest.approx({("A", "B"): 15., ("A", "T"): 30., ("B", "T"): 30.})
    with pytest.raises(ValueError):
        rcnet.dc_network(net.replace("C1", "V1"))


def test_magic_capacitor_units_and_plate_accounting():
    models = {"nmos": "nmos_3p3"}
    assert rcnet._nm("0.26715m", "gf180mcu") == rcnet._nm("267.15u", "gf180mcu") == 267150
    header = """.subckt flat VSS OUT IP
X0 OUT IP.t0 VSS VSS nfet_03v3 l=0.5u w=0.8u as=0.48p ps=2.8u ad=0.48p pd=2.8u
R0 IP IP.t0 12
C0 IP.t0 OUT 3f
"""
    mim = "X1 OUT IP cap_mim_2f0_m4m5_noshield c_width=6u c_length=5u\n"
    c = replace(CORE, passives=[Passive("C1", "C", "IP", "OUT", 30 * 1.99e-15 + 22 * 2.383e-16)])
    net, _ = rcnet.adapt(header + mim + ".ends", c, models)
    assert "CunitX1 OUT IP" in net
    with pytest.raises(ValueError):
        rcnet.adapt(header + mim.replace("6u", "8u") + ".ends", c, models)
    c = replace(CORE, passives=[Passive("C1", "C", "IP", "OUT", 3e-15)])
    net, _ = rcnet.adapt(header + ".ends", c, models)
    assert net.count("3f") == 1 and "Cunit" not in net
    with pytest.raises(ValueError, match="missing plate"):
        rcnet.adapt(header.replace("3f", "1f") + ".ends", c, models)


def test_feedback_matches_exact_tied_diffusions():
    c = replace(CORE, mos=[replace(CORE.mos[0], d="VSS")])
    ext = "device msubckt nfet_03v3 20 -40 21 -39 l=100 w=160 VSS IP 200 0 VSS 0 0 VSS 320 38400,880"
    feedback = 'box 20 -40 120 120\nfeedback add "device missing 1 terminal; connecting remainder to node VSS" pale'
    assert pex._tied_terminals(feedback, ext, c)
    assert not pex._tied_terminals(feedback, ext, CORE)
    assert not pex._tied_terminals(feedback, ext.replace("w=160", "w=200"), c)
    assert not pex._tied_terminals(feedback.replace("VSS", "VDD"), ext, c)
    assert not pex._tied_terminals(feedback + "\n" + feedback, ext, c)


def test_model_bins_keep_both_boundaries():
    bins = "".join(f".model m{i} lmin=4e-7 lmax=6e-7 wmin={i}e-6 wmax={i+1}e-6\n" for i in range(1, 4))
    output = spice._bins(bins + ".ends m\n", (2000,), 500)
    assert "m1" in output and "m2" in output and "m3" not in output and ".ends m" in output
    with pytest.raises(ValueError, match="unmatched"):
        spice._bins(bins, (5000,), 500)


def test_acceptance_uses_released_comparator_threshold():
    pytest.importorskip("pandas")
    probes = dict(negative_v=-.46, reset_v=.002, positive_v=.47, tail_v=.19, i_vdd=-7e-6)
    assert families._score("comparator", probes, 1.8)["functionality"] == "functional"
    probes["positive_v"] = .33
    assert families._score("comparator", probes, 1.8)["functionality"] == "nonfunctional"


def test_seeded_dc_uses_released_bias_points_and_no_extra_sources(tmp_path, monkeypatch):
    inputs = tmp_path / "guesses.dat"
    np.savetxt(inputs, [[-1, 3.3, .825, 1.5], [0, 3.3, 1.65, 1.65], [1, 3.3, 2.475, 2.0]])
    text = """.subckt flat VDD VSS VIN OUT
X1 OUT VIN.t2 a_12.t3 VSS foo
R1 VIN VIN.t2 2
R2 VDD a_12.t3 1
.ends
.control
dc Vaxis -1 1 1
.endc"""
    calls = []

    def run(point, name, deck, tool):
        command = next(line for line in deck.splitlines() if line.startswith("dc "))
        _, _, first, last, _ = command.split()
        assert first == last
        assert ".nodeset v(xdut.xcore.a_12.t3)=" in deck
        assert ".nodeset v(xdut.xcore.VIN.t2)=" in deck
        assert text.split(".control")[0] == deck.split(".nodeset")[0]
        (point / "traces.dat").write_text(f"{first} 1.2\n")
        calls.append(float(first))

    monkeypatch.setattr(spice, "run", run)
    families._seeded_dc(tmp_path, text, "dc Vaxis -1 1 1".split(), {"B": "a_12#"}, inputs, "ngspice")
    assert calls == [-1, 0, 1]
    assert list(np.loadtxt(tmp_path / "traces.dat")[:, 0]) == calls


def test_representative_corners_and_repeated_losses():
    with (DOCS / "expanded/index.csv").open() as stream:
        examples = {r["design_id"]: r for r in csv.DictReader(stream) if r["representative"] == "True"}
    with (DOCS / "coverage/representatives.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == len({r["condition_id"] for r in rows}) == 171
    assert {(r["design_id"], r["corner"]) for r in rows} == {
        (key, corner) for key in examples for corner in postlayout.CORNERS}
    assert all(r["gds_sha256"] == examples[r["design_id"]]["gds_sha256"] for r in rows)
    losses = {r["condition_id"] for r in rows if r["lost_function"] == "True"}
    with (DOCS / "coverage/refined.csv").open() as stream:
        repeated = list(csv.DictReader(stream))
    assert len(losses) == len(repeated) == 5 and {r["condition_id"] for r in repeated} == losses
    assert all(r["pre_functionality"] == "functional" and r["post_functionality"] == "nonfunctional"
               for r in repeated)


def test_saved_non_ota_study():
    root = DOCS / "postlayout/families"
    with (DOCS / "expanded/index.csv").open() as stream:
        library = {r["design_id"]: r for r in csv.DictReader(stream) if postlayout.study_entry(r)}
    with (root / "results.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    summary = json.loads((root / "summary.json").read_text())
    assert len(rows) == summary["comparisons"] == 3 * len(library) == 735
    assert summary["layouts"] == summary["simulated_layouts"] == 245
    assert summary["missed_comparisons"] == 0 and "errors" not in summary
    assert {(r["design_id"], r["corner"]) for r in rows} == {
        (key, corner) for key in library for corner in postlayout.CORNERS}
    for r in rows:
        entry = library[r["design_id"]]
        assert all(r[key] == entry[key] for key in ("gds_sha256", "category", "topology", "pdk", "fingers"))
        assert int(r["wire_r"]) > 0 and int(r["wire_c"]) > 0
        assert (r["release_functionality"] == r["pre_functionality"]) == (r["reproduced"] == "True")
        assert (r["pre_functionality"] == "functional" and r["post_functionality"] != "functional") == (
            r["lost_function"] == "True")
    categories = {r["category"] for r in rows}
    assert len(categories) == summary["families"] == 32
    assert len({r["design_id"] for r in rows if r["lumped_nets"]}) == summary["lumped_layouts"] == 21
    assert sum(r["reproduced"] == "True" for r in rows) == summary["reproduced"] == 717
    assert sum(r["pre_functionality"] == "functional" for r in rows) == summary["pre_functional"] == 511
    assert sum(r["post_functionality"] == "functional" for r in rows) == summary["post_functional"] == 469
    losses = {r["condition_id"] for r in rows if r["lost_function"] == "True"}
    assert len(losses) == summary["lost_function"] == 45
    for category in categories:
        with (root / f"{category}.csv").open() as stream:
            metrics = list(csv.DictReader(stream))
        assert [m["condition_id"] for m in metrics] == [r["condition_id"] for r in rows if r["category"] == category]
        for m in metrics:
            for key, value in m.items():
                if key.startswith("delta_") and value:
                    pre, post = float(m["pre_" + key[6:]]), float(m["post_" + key[6:]])
                    assert float(value) == pytest.approx(post - pre)
    with (root / "refined.csv").open() as stream:
        repeats = list(csv.DictReader(stream))
    assert len(repeats) == 42
    assert {r["condition_id"] for r in repeats} == losses - {
        r["condition_id"] for r in rows if r["category"] == "sensorhub"}
    assert all(r["pre_functionality"] == "functional" and r["post_functionality"] == "nonfunctional"
               for r in repeats)


def test_bank_results_keep_device_pairs():
    with (DOCS / "expanded/banks.csv").open() as stream:
        banks = list(csv.DictReader(stream))
    with (DOCS / "expanded/index.csv").open() as stream:
        current = {r["design_id"]: r for r in csv.DictReader(stream) if r["topology"].startswith("bank_")}
    assert {r["design_id"] for r in banks} == current.keys()
    assert len(banks) == 16
    for r in banks:
        assert all(current[r["design_id"]][k] == r[k] for k in ("gds_sha256", "area_um2", "symmetry_pairs"))
    assert sum(int(r["symmetry_pairs"]) for r in banks) == 556
    assert sum(float(r["area_um2"]) for r in banks) < .35 * sum(float(r["before_area_um2"]) for r in banks)


def test_two_tone_function_requires_both_components():
    pytest.importorskip("pandas")
    if not hasattr(families.dataset()[1], "radio"):
        pytest.skip("Anakim release predates two-tone classes")
    raw = dict(q_as=3e-5, q_ac=5e-5, q_bs=0., q_bc=6e-5, q_ims=0., q_imc=0., i_sup=-1e-6, v_rms=.1)
    for kind in families.TWO_TONE:
        # The PA bench applies 50 mV per tone, the other benches use 10 mV.
        factor = 5 if kind == "pa" else 1
        probes = {k: v * factor if k.startswith("q_") else v for k, v in raw.items()}
        measured = families._score(kind, probes, 1.8)
        assert measured["functionality"] == "functional"
        assert measured["tone1_v"] == pytest.approx(2 * factor * np.hypot(3e-5, 5e-5))
        assert measured["tone2_v"] == pytest.approx(factor * 1.2e-4)
        assert measured["supply_power_w"] == pytest.approx(1.8e-6)
        weak = dict(probes, q_bc=factor * 4e-5)
        assert families._score(kind, weak, 1.8)["functionality"] == "nonfunctional"


def test_oscillator_timing_and_absent_crossings():
    time = np.arange(27, dtype=float)
    signal = np.tile([-1., 1.], 14)[:-1]
    signal[24] = -3.
    # The first rising edge after t=3 is at 4.5, the eleventh at 24.75.
    assert families.measure(time, signal, "trig", [3.]) == 20.25
    assert families.measure(time, signal, "trig", [5.]) is None
    pytest.importorskip("pandas")
    raw = {f"{key}_{side}": value for side in ("lo", "hi") for key, value in
           dict(i=-1e-3, max=.5, min=-.5, early=.3, rms=.3).items()}
    raw.update(cycles_lo_s=1e-8, cycles_hi_s=None)
    metrics = families._score("vco", raw, 1.8)
    assert metrics["frequency_lo_hz"] == pytest.approx(1e9)
    assert metrics["frequency_hi_hz"] is metrics["tuning_slope_hz_per_v"] is None
    assert metrics["functionality"] == "nonfunctional"
