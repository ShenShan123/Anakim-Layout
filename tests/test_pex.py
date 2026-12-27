"""Regression checks for input parasitics without requiring Magic in the test environment."""

import csv
from pathlib import Path
from statistics import median

import pytest

from anakim_layout.verification import pex


EXT = """scale 1000 2 1
node "IP" 25 500 0 0 m1
node "IM" 30 250 0 1 m1
cap "IP" "VDD" 100
cap "IM" "IP" 25
"""
SPICE = """X0 S IP.t0 D B nfet_03v3 l=0.5u w=3u
X1 S IM.t0 D B nfet_03v3 l=0.5u w=3u
R0 IP IP.t0 10
R1 IP IP.n0 4
R2 IP.n0 IP.t0 6
R3 IM IM.t0 12
"""


def test_input_network():
    data = pex.read_metrics(EXT, SPICE, {"IP": 1, "IM": 1}, 2)
    assert data["IP"]["cap_ff"] == pytest.approx(1.25)
    assert data["IM"]["cap_ff"] == pytest.approx(0.55)
    assert data["IP"]["mean_r_ohm"] == pytest.approx(5)
    assert data["IM"]["mean_r_ohm"] == pytest.approx(12)
    with pytest.raises(ValueError, match="gate paths"):
        pex.read_metrics(EXT, SPICE.replace("R3 IM", "R3 OPEN"), {"IP": 1, "IM": 1}, 2)
    with pytest.raises(ValueError, match="MOS fingers"):
        pex.read_metrics(EXT, SPICE, {"IP": 1, "IM": 1}, 3)
    with pytest.raises(ValueError, match="capacitance"):
        pex.read_metrics(EXT.replace('node "IM"', 'node "OTHER"'), SPICE, {"IP": 1, "IM": 1}, 2)


def test_centroid_report():
    root = Path(__file__).resolve().parents[1] / "docs"
    with (root / "align/centroid.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    with (root / "expanded/index.csv").open() as stream:
        release = {r["design_id"]: r for r in csv.DictReader(stream)}
    assert len(rows) == 43
    for row in rows:
        assert row["lvs"] == "True"
        if row["variant"] != "align":
            assert row["drc"] == "True"
        if row["variant"] == "centroid":
            assert float(row["centroid_distance_um"]) == 0
            assert float(row["ip_edge_um"]) == float(row["im_edge_um"]) == 0
            assert row["ip_cuts"] == row["im_cuts"]
            if row["cohort"] == "release":
                assert float(release[row["design_id"]]["area_um2"]) == float(row["mask_um2"])
        for metric, prefix in (("cap_ff", "c"), ("mean_r_ohm", "r")):
            a, b = (float(row[pin + "_" + metric]) for pin in ("ip", "im"))
            assert a > 0 and b > 0
            assert float(row[prefix + "_mismatch_pct"]) == pytest.approx(200 * abs(a-b) / (a+b), abs=0.0001)
    controls = [r for r in rows if r["cohort"] == "nf4"]
    for metric in ("metal_mismatch_pct", "c_mismatch_pct", "r_mismatch_pct"):
        after, before = (median(float(r[metric]) for r in controls if r["variant"] == v)
                         for v in ("centroid", "mirror"))
        assert after < before
