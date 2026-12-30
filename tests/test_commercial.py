"""Exercise the licensed tool interfaces without needing licenses in CI."""

import csv
from hashlib import sha256
import json
from pathlib import Path
import sys

import gdstk
import numpy as np
import pytest

from anakim_layout.agents import electrical
from anakim_layout.circuit import Circuit, Mos
from anakim_layout.verification import ics55, openaccess, postlayout, printing, spice, tools


SWEEP = [(["tran", "1n", "1n", "0", "1n"], ["v(op,om)", "i(vsup)"])]
HSPICE = """transient analysis tnom= 27 temp= 25.000
x

 time    voltage
         op
         om
 0       0.2
 1e-9    0.3
y
x

 time    current
         vsup
 0       -1e-6
 1e-9    -2e-6
y
"""
SPECTRE = """Transient Analysis tnom= 27.0 temp= 25.0
x
 time v(op,om) i(Vsup)
 0 0.2 -1e-6
 1e-9 0.3 -2e-6
y
"""


@pytest.mark.parametrize("name,table", [("hspice", HSPICE), ("spectre", SPECTRE)])
def test_print_tables_and_native_options(tmp_path, monkeypatch, name, table):
    def simulate(work, log, command, *, timeout):
        deck = (work / "functional.sp").read_text()
        assert ".control" not in deck and ".print tran v(op,om) i(vsup)" in deck
        if name == "hspice":
            assert command == [name, "-i", "functional.sp", "-o", "functional"]
            assert ".option delmax=1n" in deck
            (work / "functional.lis").write_text(table + "***** job concluded")
            return ""
        assert command[:3] == [name, "+spice", "functional.sp"]
        assert "accuracy options reltol=" in deck and ".tran 1n 1n 0 1n" in deck
        (work / "functional.print").write_text(table)
        return "spectre completes with 0 errors, 1 warning, and 0 notices."

    monkeypatch.setattr(tools, "run", simulate)
    data, = printing._run(tmp_path, "functional", ["* test"], SWEEP, name, name, 25)
    np.testing.assert_array_equal(data, [[0, .2, -1e-6], [1e-9, .3, -2e-6]])
    monkeypatch.setattr(tools, "run", lambda *a, **kw: "FATAL (SPECTRE-209)")
    (tmp_path / "functional.lis").write_text(table + "**error**\n***** job concluded")
    with pytest.raises(RuntimeError, match="did not finish"):
        printing._run(tmp_path, "functional", ["* test"], SWEEP, name, name, 25)


@pytest.mark.parametrize("old,new", [
    ("-2e-6", "nan"), ("25.000", "125"), ("1e-9    -2", "1e-8    -2"),
    ("vsup", "vother"), ("current", "voltage"), ("y\n", ""), ("1e-9    0.3", "1e-9"),
])
def test_reject_partial_or_wrong_print_evidence(old, new):
    with pytest.raises(ValueError):
        printing.tables(HSPICE.replace(old, new), "hspice", SWEEP, 25)


def test_worker_selects_only_a_known_engine(tmp_path, monkeypatch):
    (tmp_path / "sky130A.tech").touch()
    monkeypatch.setenv("ANAKIM_MAGIC_TECH", str(tmp_path))
    monkeypatch.setenv("MAGIC", sys.executable)
    monkeypatch.setenv("ANAKIM_SIMULATOR", "spectre")
    launcher = tmp_path / "spectre"
    launcher.symlink_to(sys.executable)
    monkeypatch.setenv("SPECTRE", str(launcher))
    _, args = electrical.environment("sky130", tmp_path, ["TT"])
    assert args.simulator == "spectre" and args.spectre == launcher
    monkeypatch.setenv("ANAKIM_SIMULATOR", "unsupported")
    with pytest.raises(ValueError, match="ANAKIM_SIMULATOR"):
        electrical.environment("sky130", tmp_path, ["TT"])
    electrical.environment("sky130", tmp_path, ["TT"], extract_only=True)


def test_unsupported_mode_never_falls_back_to_magic(tmp_path, monkeypatch):
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["postlayout", "--extractor", "starrc", "--block", str(tmp_path),
                                      "--out", str(out)])
    with pytest.raises(SystemExit, match="2"):
        postlayout.main()
    assert not out.exists()


def test_sky130_translation_is_local_and_deterministic(tmp_path):
    files = [tmp_path / f"model{i}" for i in range(6)]
    for i, f in enumerate(files):
        f.write_text(f"* file {i}")
    files[1].write_text("M1 d g s b nfet L={l} W={w}")
    files[3].write_text('.include "model5"')
    files[5].write_text(".param offset={MC_MM_SWITCH*AGAUSS(0,1.0,1)}")
    cards = spice._sky130(files, (), 500, "spectre")
    assert "L='l' W='w'" in cards[3] and cards[5] == ".param offset='0'"
    assert files[3].read_text() == '.include "model5"'
    files[5].write_text(".param offset=agauss(1,1,1)")
    with pytest.raises(ValueError, match="random"):
        spice._sky130(files, (), 500, "hspice")


CORE = Circuit("unit", "ota", "icsprout55", {},
               mos=[Mos("M1", "nmos", "OUT", "IP", "VSS", "VSS", 800, 1)],
               ports=["IP", "OUT", "VSS"])
MODELS = {"nmos": "nm1p2_svt_lp", "pmos": "pm1p2_svt_lp"}
DSPF = """*|DSPF 1.5
.SUBCKT UNIT VSS IP OUT
R1 IP X1#g 5.5 $M1
C1 X1#g OUT 1.0e-15
X1 OUT X1#g VSS VSS nm1p2_svt_lp L=0.1u W=8e-7
+ AD=.1p AS=.1p PD=1u PS=1u multi=1 mr=1 nf=1 prelayout=0
.ENDS
"""


def test_dspf_preserves_terminals_and_junctions():
    core, probes, stats = ics55.adapt(DSPF, CORE, MODELS)
    assert stats == dict(fingers=1, strips=0, wire_r=1, wire_c=1, well_diodes=0)
    assert "R0 IP rc_3 5.5" in core and "C1 rc_3 OUT 1.0e-15" in core
    assert "X1 OUT rc_3 VSS VSS nm1p2_svt_lp" in core and "ad=.1p" in core
    assert core.endswith("Xdut 0 IP OUT flat") and probes["IP"] == "IP"


@pytest.mark.parametrize("extractor,solver", [("starrc", "hspice"), ("quantus", "spectre")])
def test_worker_pins_ics55_and_attributes_dspf_load(tmp_path, monkeypatch, extractor, solver):
    monkeypatch.setenv("ICS55_ROOT", str(tmp_path))
    monkeypatch.setenv("ANAKIM_EXTRACTOR", extractor)
    monkeypatch.setenv("ANAKIM_SIMULATOR", solver)
    monkeypatch.setattr(tools, "executable", lambda name: tmp_path / name)
    tech, args = electrical.environment(CORE.pdk, tmp_path, ["TT"])
    assert tech is None and args.icsprout55 == tmp_path and args.extractor == extractor
    assert getattr(args, solver) == tmp_path / solver
    pex = tmp_path / CORE.pdk / CORE.topology / "pex"
    pex.mkdir(parents=True)
    text = DSPF.replace("5.5", "5500m").replace("X1 OUT", "C2 IP X1#g 2f\nC3 IP VSS 5e-16\nX1 OUT")
    core, probes, stats = ics55.adapt(text, CORE, MODELS)
    stats.update(dspf_sha256=sha256(text.encode()).hexdigest(), gds_sha256="1"*64)
    netlist = pex / "result.dspf"
    netlist.write_text(text)
    (pex / "extraction.json").write_text(json.dumps(dict(stats, topology="unit", extractor=extractor,
                                                         netlist=netlist.name)))
    prepared = CORE, "", core, probes, stats
    graph = electrical._network(tmp_path, prepared)
    assert graph["cap_ff"] == pytest.approx(dict(IP=1.5, OUT=1, VSS=.5))
    assert graph["distributed_nets"] == 1 and graph["lumped_nets"] == []
    assert json.loads((tmp_path / graph["graph"]).read_text())["resistors_ohm"][0][2] == 5.5
    netlist.write_text(text + "stale")
    with pytest.raises(ValueError, match="DSPF extraction"):
        electrical._network(tmp_path, prepared)
    monkeypatch.setenv("ANAKIM_EXTRACTOR", "klayout")
    with pytest.raises(ValueError, match="StarRC"):
        electrical.environment(CORE.pdk, tmp_path, ["TT"])


def test_worker_requires_ics55_kit(monkeypatch, tmp_path):
    monkeypatch.delenv("ICS55_ROOT", raising=False)
    monkeypatch.delenv("ANAKIM_SIMULATOR", raising=False)
    monkeypatch.delenv("ANAKIM_EXTRACTOR", raising=False)
    with pytest.raises(ValueError, match="ICS55_ROOT"):
        electrical.environment(CORE.pdk, tmp_path, ["TT"])


@pytest.mark.parametrize("old,new", [
    ("UNIT VSS", "UNIT VDD"), ("multi=1", "multi=2"), ("nf=1", "nf=2"),
    ("L=0.1u", "L=0.2u"), ("W=8e-7", "W=7e-7"), ("prelayout=0", "prelayout=1"),
    ("IP X1#g 5.5", "IP OUT 1"), ("IP X1#g 5.5", "IP floating 1"),
    ("5.5", "NaN"), ("1.0e-15", "-0.1p"), ("C1 ", "R1 "), ("AD=.1p ", ""), (".ENDS", ""),
])
def test_bad_dspf_fails(old, new):
    with pytest.raises(ValueError):
        ics55.adapt(DSPF.replace(old, new), CORE, MODELS)


def test_quantus_waits_for_field_solver_output_and_checks_counts(tmp_path, monkeypatch):
    log, net = tmp_path / "quantus.log", tmp_path / "result.dspf"
    log.write_text("Quantus terminated normally\n")
    net.write_text(DSPF)
    with pytest.raises(ValueError, match="missing"):
        ics55._quantus_report(log, net, 0)
    final = ("Quantus terminated normally\nDONE OUTPUT stage\nShorted Incomplete Nets: 0\n"
             "Output statistics:\n R: 1\n C: 1\n")
    monkeypatch.setattr(ics55.time, "sleep", lambda seconds: log.write_text(final))
    ics55._quantus_report(log, net, ics55.time.monotonic() + 2)
    for bad in (final.replace("C: 1", "C: 2"), final.replace("Nets: 0", "Nets: 1"), final + "ERROR failed"):
        log.write_text(bad)
        with pytest.raises(ValueError):
            ics55._quantus_report(log, net, 0)


def _library():
    child = gdstk.Cell("mos")
    child.add(gdstk.rectangle((0, 0), (1, 2), layer=42, datatype=1))
    top = gdstk.Cell("TOP")
    top.add(gdstk.Reference(child, (2, 0), x_reflection=True), gdstk.Label("OUT", (1, 1), layer=82, texttype=6))
    return gdstk.Library(unit=1e-6, precision=1e-9).add(child, top)


@pytest.mark.parametrize("fault", ["layer", "pin", "location", "mirror", "hierarchy"])
def test_openaccess_detects_changed_masks_and_hierarchy(tmp_path, fault):
    lib = _library()
    child, top = lib.cells
    out = tmp_path / "readback.gds"
    lib.write_gds(out)
    assert openaccess.compare(_library(), out) == dict(cells=2, polygons=1, labels=1, references=1)
    if fault == "layer":
        child.polygons[0].datatype = 0
    elif fault == "pin":
        top.labels[0].text = "IN"
    elif fault == "location":
        top.labels[0].origin = (1.001, 1)
    elif fault == "mirror":
        top.references[0].x_reflection = False
    else:
        top.flatten()
    lib.write_gds(out)
    with pytest.raises(ValueError, match="changed"):
        openaccess.compare(_library(), out)


def test_saved_comparisons_match_the_verified_release():
    docs = Path(__file__).resolve().parents[1] / "docs"

    def read(path):
        with (docs / path).open() as stream:
            return list(csv.DictReader(stream))

    release = {r["design_id"]: r for r in read("release/index.csv")}
    imports = read("commercial/openaccess.csv")
    assert len(imports) == 10
    assert {(r["tool"], r["pdk"]) for r in imports} == {
        (tool, pdk) for tool in ("custom-compiler", "virtuoso") for pdk in postlayout.TECHS}
    rows = read("commercial/measurements.csv")
    assert len({(r["simulator"], r["extractor"], r["condition_id"]) for r in rows}) == len(rows) == 100
    for r in rows + imports:
        assert all(r[k] == release[r["design_id"]][k] for k in ("topology", "pdk", "gds_sha256"))
    for r in rows:
        assert r["reproduced"] == "True" and r["pre_functionality"] == "functional"
        if r["metric"] == "gm_s":
            assert float(r["schematic"]) == pytest.approx(float(r["release"]), rel=.001, abs=1e-9)
        if r["extractor"] in ("quantus", "starrc"):
            assert r["pdk"] == "icsprout55" and len(r["dspf_sha256"]) == 64
            assert int(r["wire_c"]) > 0 and int(r["wire_r"]) > 0
    losses = [r for r in rows if r["lost_function"] == "True"]
    assert {r["simulator"] for r in losses} == {"spectre", "hspice", "ngspice"}
    assert len(losses) == 3
    for r in losses:
        assert (r["pdk"], r["topology"], r["corner"]) == ("gf180mcu", "tg_mux", "SS")
        assert float(r["schematic"]) < .08 * float(r["vdd_v"]) < float(r["extracted"])
