"""Finite size grids, cached generation and independent verification paths."""

import csv
from dataclasses import replace
from math import prod
from pathlib import Path

import gdstk
import pytest

from anakim_layout import circuit, layout, reference
from anakim_layout.tech import TECHS
from anakim_layout.verification import batch, klayout, parameters


def test_physical_grids():
    axes = parameters.axes("ota_5t", "sky130")
    assert list(axes) == [("inp", "minp"), ("mir", "mmir"), ("tail", "mtail")]
    pairs = axes["inp", "minp"]
    assert len(pairs) == len(set(pairs)) == 17
    assert {w for w, m in pairs if m > 1} == {3000}
    assert set(parameters.axes("flash_3b", "sky130")) == {("width",), ("rk",)}
    assert set(parameters.axes("cmos_driver", "gf180mcu")) == {("highw",), ("loww",)}
    total = 0
    for name in circuit.topologies():
        for pdk in TECHS:
            grid = parameters.axes(name, pdk)
            assert all(len(options) == len(set(options)) for options in grid.values())
            total += prod(map(len, grid.values()))
            reference.check_instances(circuit.load(name, pdk, next(parameters.combinations(name, pdk))))
    assert total == 3_782_540


def test_parameter_report_covers_every_grid():
    with (Path(__file__).resolve().parents[1] / "docs/parameters.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    tree = circuit.topologies()
    assert len(rows) == len(TECHS) * len(tree)
    assert {(r["pdk"], r["topology"]) for r in rows} == {(p, n) for p in TECHS for n in tree}
    for r in rows:
        size = prod(map(len, parameters.axes(r["topology"], r["pdk"]).values()))
        assert tree[r["topology"]] == r["category"]
        assert int(r["failures"]) == 0
        assert all(int(r[field]) == size for field in ("grid", "generated", "drc_clean", "lvs_clean"))
        assert 0 < int(r["released"]) <= int(r["deck_lvs"]) <= size
        assert int(r["python_extractions"]) == (size if r["category"] in ("ldo", "opamp") else 0)
        assert 0 < float(r["min_area_um2"]) <= float(r["max_area_um2"])
    assert sum(int(r["design_ids"]) for r in rows) == 491_520
    assert sum(int(r["released"]) for r in rows) == 315_824


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_cached_landing_changes_and_array_roundtrip(tech, tmp_path):
    cache = layout.SweepCache()
    array = batch.BlockArray()
    total = 0
    for width in (600, 1000, 2000):
        sizes = dict(inp=width, mir=1500, tail=3000, drive=2500, sink=600, ccpf=1)
        c = circuit.load("nested_miller", tech.name, sizes)
        reference.check_instances(c)
        gds = tmp_path / f"{width}.gds"
        info = layout.write_gds(c, tech, gds, cache=cache)
        parameters.check_readback(c, tech, gds, info)
        layout.write_gds(c, tech, tmp_path / "original.gds")
        assert gds.read_bytes() == (tmp_path / "original.gds").read_bytes()
        array.add(gds)
        total += len(gdstk.read_gds(str(gds)).top_level()[0].get_polygons())
    assert len(cache.plans) == 1
    path = tmp_path / "array.gds"
    array.write(path)
    top, = gdstk.read_gds(str(path)).top_level()
    assert len(top.get_polygons()) == total
    assert len(top.labels) == 3 * len(c.ports)


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_flat_extraction_detects_wrong_network_and_value(tech, tmp_path):
    pytest.importorskip("klayout.db")
    from anakim_layout.verification.extraction import check_masks

    for name in ("pmos_input", "split_source", "nested_miller"):
        c = circuit.load(name, tech.name, next(parameters.combinations(name, tech.name)))
        reference.check_instances(c)
        gds = tmp_path / f"{name}.gds"
        layout.write_gds(c, tech, gds)
        check_masks(tech, gds, c)
        for wrong in (replace(c.mos[0], g="VDD"), replace(c.mos[0], width=c.mos[0].width * 2),
                      replace(c.mos[0], fingers=2)):
            with pytest.raises(ValueError, match="networks differ"):
                check_masks(tech, gds, replace(c, mos=[wrong, *c.mos[1:]]))
        for i, part in enumerate(c.passives):
            changed = list(c.passives)
            changed[i] = replace(part, value=part.value * 1.03)
            with pytest.raises(ValueError, match="networks differ"):
                check_masks(tech, gds, replace(c, passives=changed))


@pytest.mark.skipif(not klayout.available(), reason="requires KLayout")
def test_batch_lvs_does_not_reuse_first_case(tmp_path):
    tech = TECHS["sky130"]
    cases = []
    for i in range(2):
        stem = tmp_path / str(i)
        sizes = next(parameters.combinations("ota_5t", tech.name))
        c = circuit.load("ota_5t", tech.name, sizes)
        layout.write_gds(c, tech, stem.with_suffix(".gds"))
        if i:
            sizes["tail"] *= 2
        stem.with_suffix(".cir").write_text(reference.spice(c.topology, sizes, c.ports, tech.length / 1000))
        cases.append((stem, c))
    a, b = batch.run_lvs(tech, tmp_path, cases)
    assert a["clean"] and b["reasons"] == ["netlists differ"]
