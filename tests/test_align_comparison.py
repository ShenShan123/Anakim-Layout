"""Check the published comparison without requiring the external ALIGN executable."""

import csv
from pathlib import Path

import pytest

from benchmarks.compare_align import OTAS, RELEASED, align_spice, input_geometry
from anakim_layout import circuit, layout
from anakim_layout.tech import SKY130

ROOT = Path(__file__).resolve().parents[1]


def test_same_sizing_and_hierarchical_spice():
    c = circuit.load("linear_deg_41", "sky130", dict(width=750, mir=2300, rk=3))
    lines = align_spice(c, 500).splitlines()
    assert len(lines) == len(c.mos) + len(c.passives) + 2
    assert len({s.split()[0] for s in lines[1:-1]}) == len(lines) - 2
    assert all(s.startswith("R") for s in lines[1 + len(c.mos):-1])
    for line, m in zip(lines[1:1 + len(c.mos)], c.mos, strict=True):
        assert line.split()[1:5] == [m.d, m.g, m.s, m.b]
        assert line.endswith(f"l=500e-9 w={m.width}e-9 nf={m.fingers} m=1")


def test_comparison_report():
    with (ROOT / "docs/align/comparison.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    with (ROOT / "docs/expanded/index.csv").open() as stream:
        release = {r["topology"]: r for r in csv.DictReader(stream) if r["pdk"] == "sky130"}
    with (ROOT / "docs/align/centroid.csv").open() as stream:
        mirror = {r["topology"]: r for r in csv.DictReader(stream)
                  if r["cohort"] == "release" and r["variant"] == "mirror"}
    assert len(rows) == 2 * (len(RELEASED) + 2 * len(OTAS))
    clean = []
    for a, b in zip(rows[::2], rows[1::2], strict=True):
        assert (a["tool"], b["tool"]) == ("anakim", "align")
        for field in ("cohort", "topology", "design_id", "mos", "fingers", "length_nm"):
            assert a[field] == b[field]
        assert a["drc"] == a["lvs"] == "True"
        if a["cohort"] == "release":
            source = release[a["topology"]]
            assert a["design_id"] == source["design_id"]
            prior = mirror.get(a["topology"])
            assert float(a["mask_um2"]) == float(prior["mask_um2"] if prior else source["area_um2"])
            assert not b["mask_um2"] and b["status"] in ("width_grid", "timeout")
        else:
            assert not a["design_id"] and a["length_nm"] == "150"
            assert b["lvs"] == "True"
            if b["drc"] == "True":
                clean.append((float(a["mask_um2"]), float(b["mask_um2"])))
    assert len(clean) == 6
    anakim, align = zip(*clean)
    assert round(100 * (1 - sum(anakim) / sum(align)), 1) == 26.1


def test_extracted_pair_metrics(tmp_path):
    db = pytest.importorskip("klayout.db")
    from dataclasses import replace
    c = circuit.load("ota_5t", "sky130", dict(inp=840, mir=1260, tail=1680, minp=4, mmir=4, mtail=4))
    tech = replace(SKY130, length=150, mos=replace(SKY130.mos, poly_gap=90))
    path = tmp_path / "test.gds"
    layout.write_gds(c, tech, path, common_centroid=False)
    lib = db.Layout()
    lib.read(str(path))
    top = lib.top_cell()
    top.flatten(True)
    metrics = input_geometry(lib, top, top.bbox())
    assert metrics["mirror_x"] and metrics["centroid_distance_um"] == 6.4
    assert metrics["ip_cuts"] == metrics["im_cuts"] == 8
    assert metrics["ip_edge_um"] == metrics["im_edge_um"] == 0
