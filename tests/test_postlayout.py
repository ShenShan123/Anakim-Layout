"""Exercise the post-layout checks without requiring external PDK installations."""

import csv
import json
from pathlib import Path

import numpy as np
import pytest

from anakim_layout.circuit import Circuit, Mos
from anakim_layout.verification import ota, postlayout, rcnet


MODELS = {"nmos": "nmos_3p3", "pmos": "pmos_3p3"}
DUT = Circuit("example", "ota", "gf180mcu", {},
              mos=[Mos("M1", "nmos", "OUT", "IP", "VSS", "VSS", 800, 1)],
              ports=["IP", "OUT", "VSS"])
NET = """.subckt flat VSS OUT IP
X0 OUT IP.t0 VSS VSS nfet_03v3 l=0.5u w=0.8u as=0.48p ps=2.8u ad=0.48p pd=2.8u
R0 IP.n1 IP.t0 12
R1 IP IP.n1 4
C0 IP.n1 OUT 0.23f
C1 IP VSS 0
.ends
"""


def test_checked_rc_keeps_geometry_and_port_order():
    net, stats = rcnet.adapt(NET, DUT, MODELS)
    assert stats == dict(wire_r=2, wire_c=1, strips=0, fingers=1)
    assert "nmos_3p3 l=0.5u w=0.8u as=0.48p" in net
    assert "R0 IP.n1 IP.t0 12" in net and "C0 IP.n1 OUT 0.23f" in net
    assert net.endswith("Xdut 0 OUT IP flat")


@pytest.mark.parametrize("old, new", [
    ("IP.t0 12", "open 12"), ("IP.n1 4", "OUT 4"), ("w=0.8u", "w=1u"),
    ("l=0.5u", "l=0.6u"), ("pd=2.8u", "m=2"), ("VSS OUT IP", "VSS OUT X"),
    ("0.23f", "0"), ("0.23f", "nanf"), ("12\n", "-12\n"), (".ends", ""),
])
def test_bad_pex_rejected(old, new):
    with pytest.raises(ValueError):
        rcnet.adapt(NET.replace(old, new), DUT, MODELS)


def test_sweep_validation_and_measurements(tmp_path):
    np.savetxt(tmp_path / "dc.dat", [[-.001, -2e-9, 0], [0, 0, -5e-6], [.001, 2e-9, 0]])
    freq = np.logspace(0, 12, 145)
    np.savetxt(tmp_path / "ac.dat", np.c_[freq, 60 - 10*np.log10(freq)])
    np.savetxt(tmp_path / "rail.dat", [[1e3, -12]])
    pulse = np.c_[np.linspace(0, 3e-9, 31), np.linspace(0, .03, 31)]
    np.savetxt(tmp_path / "pulse.dat", pulse)
    m = ota.measurements(tmp_path, 1.8)
    assert m["gm_s"] == pytest.approx(2e-6) and m["functionality"] == "functional"
    assert m["supply_power_w"] == pytest.approx(9e-6)
    assert m["unity_hz"] == pytest.approx(1e6) and m["gain_db"] == 60
    assert m["psrr_1khz_db"] == pytest.approx(42)
    assert m["pulse_swing_v"] == pytest.approx(.026)
    assert ota._fall([1, 2, 3, 4], [-1, -2, -3, -4], 0) is None
    np.savetxt(tmp_path / "pulse.dat", pulse[:-1])
    with pytest.raises(ValueError, match="incomplete transient"):
        ota.measurements(tmp_path, 1.8)
    np.savetxt(tmp_path / "rail.dat", [[1e3, np.nan]])
    with pytest.raises(ValueError, match="incomplete rail"):
        ota.measurements(tmp_path, 1.8)


def test_loss_and_replay_are_independent():
    row = dict(pdk="sky130", topology="ota_5t", design_id="a", corner="TT", temperature_c="25",
               vdd_v="1.8", condition_id="b", gm_s="2e-6", functionality="functional", unity_hz="")
    good = dict(gm_s=2e-6, functionality="functional", unity_hz=None)
    bad = dict(gm_s=1e-7, functionality="nonfunctional", unity_hz=None)
    loss = postlayout.compare(row, good, bad)
    assert loss["lost_function"] and loss["reproduced"]
    assert loss["delta_unity_hz"] is None
    assert not postlayout.compare(row, bad, bad)["reproduced"]


def test_saved_ota_corners():
    docs = Path(__file__).resolve().parents[1] / "docs"
    with (docs / "expanded/index.csv").open() as stream:
        release = {r["design_id"]: r for r in csv.DictReader(stream) if r["category"] == "ota"}
    with (docs / "postlayout/results.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    summary = json.loads((docs / "postlayout/summary.json").read_text())
    assert len(rows) == summary["comparisons"] == 3 * len(release) == 48
    assert {(r["design_id"], r["corner"]) for r in rows} == {
        (design, corner) for design in release for corner in postlayout.CORNERS}
    for r in rows:
        source = release[r["design_id"]]
        assert r["gds_sha256"] == source["gds_sha256"] and r["fingers"] == source["fingers"]
        assert r["reproduced"] == "True" and r["lost_function"] == "False"
        assert 0 < int(r["distributed_nets"]) <= int(r["magic_nets"])
        for run in ("pre", "post"):
            assert (float(r[f"{run}_gm_s"]) >= 1e-6) == (r[f"{run}_functionality"] == "functional")
        assert float(r["delta_gain_db"]) == pytest.approx(float(r["post_gain_db"]) - float(r["pre_gain_db"]))
    assert sum(r["post_functionality"] == "functional" for r in rows) == summary["post_functional"] == 44
    with (docs / "postlayout/mirrored.csv").open() as stream:
        mirrors = list(csv.DictReader(stream))
    shared = {r["condition_id"]: r for r in rows}
    assert len(mirrors) == 6
    for row in mirrors:
        other = shared[row["condition_id"]]
        assert row["pre_gm_s"] == other["pre_gm_s"]
        assert row["gds_sha256"] != other["gds_sha256"]
