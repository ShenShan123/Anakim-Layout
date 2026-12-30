"""Finite size grids, cached generation and independent verification paths."""

import csv
from dataclasses import replace
from itertools import product
import json
from math import prod
from pathlib import Path
import sys

import gdstk
import pytest

from anakim_layout import circuit, layout, placement, reference
from anakim_layout.devices import passives
from anakim_layout.tech import TECHS
from anakim_layout.verification import batch, klayout, parameters, sweep


def test_passive_arithmetic_matches_grid_variables():
    assert circuit.evaluate("'0.5meg/gmu'", dict(gmu=10)) == 50_000
    expr = "'2*cpf*1p/damp'"
    assert circuit.passive_fields(expr) == {"cpf", "damp"}
    assert circuit.evaluate(expr, dict(cpf=3, damp=1.5)) == pytest.approx(4e-12, abs=0)
    assert circuit.evaluate("'rk*1k*(3-2*7/8)'", dict(rk=8)) == 10_000
    for invalid in ("rk.real", "rk()", "2**3", "1e999", "0", "-1k"):
        with pytest.raises(ValueError):
            circuit.evaluate(invalid, dict(rk=8))


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_all_passive_values_and_aspect_ratios(tech, balance55):
    """Project onto each passive's own axes, including values missing from released designs."""
    values = {"R": set(), "C": set()}
    for name, pdk in circuit.selected_cells(circuit.topologies(), {tech.name}):
        grid = parameters.axes(name, pdk)
        for inst, part in circuit.graph(name)["instances"].items():
            if "model" in part or circuit.left_out_reason(name, inst):
                continue
            words = part["definition"].split()
            expr = " ".join(words[3:])
            fields = sorted(circuit.passive_fields(expr))
            choices = [[option[0] for option in grid[field,]] for field in fields]
            for selected in product(*choices):
                values[words[0][0].upper()].add(circuit.evaluate(expr, dict(zip(fields, selected, strict=True))))
    # The LNA and receiver each add 32 distinct 10k/vb values on their processes.
    if tech.name == "icsprout55":
        extended = ("ai_rx_coupled", tech.name) in circuit.release_cells()
        expected = (440, 183) if balance55 else (398, 97) if extended else (202, 96)
        assert (len(values["R"]), len(values["C"])) == expected
    else:
        assert len(values["R"]) == (2355 if ("ai_lna", tech.name) in circuit.release_cells() else 2291)
        assert len(values["C"]) == 182
    for aspect in placement.ASPECTS:
        for value in values["R"]:
            # The strip dimensions determine resistance. Avoid retaining tens
            # of thousands of contact arrays in the device cache.
            drawn = passives.resistance(*passives._resistor_plan(tech, value, aspect))
            assert abs(drawn / value - 1) <= .01
        for value in values["C"]:
            parts = passives.capacitors(tech, value, aspect)
            assert abs(sum(p.info["drawn"] for p in parts) / value - 1) <= .01
            for part in parts:
                info = part.info
                if info["style"] == "CMIM":
                    assert info["units"] * info["width"] * info["length"] <= tech.mim["sheet"]


def test_physical_grids(expanded_cells):
    axes = parameters.axes("ota_5t", "sky130")
    assert list(axes) == [("inp", "minp"), ("mir", "mmir"), ("tail", "mtail")]
    pairs = axes["inp", "minp"]
    assert len(pairs) == len(set(pairs)) == 17
    assert {w for w, m in pairs if m > 1} == {3000}
    assert set(parameters.axes("flash_3b", "sky130")) == {("width",), ("rk",)}
    assert set(parameters.axes("cmos_driver", "gf180mcu")) == {("highw",), ("loww",)}
    assert set(parameters.axes("ag_quench", "gf180mcu")) == {("inp",), ("mir",), ("tail",)}
    assert set(parameters.axes("sky_at_1197", "sky130")) == {("width",), ("mir",)}
    assert parameters.axes("flash_preamp_6b", "sky130")[("rk",)] == [
        (v,) for v in (2, 3, 5, 8, 12, 18, 27, 40)]
    total = 0
    for name, pdk in circuit.selected_cells(circuit.topologies(), TECHS):
        grid = parameters.axes(name, pdk)
        assert all(len(options) == len(set(options)) for options in grid.values())
        if (name, pdk) in expanded_cells:
            total += prod(map(len, grid.values()))
        elif name in circuit.blocks():
            assert prod(map(len, grid.values())) == 64
        reference.check_instances(circuit.load(name, pdk, next(parameters.combinations(name, pdk))))
    assert total == 23_100_236


def test_extremes_cover_mixed_sizes_without_splitting_width_and_multiplicity(expanded_cells):
    total = 0
    for n, p in circuit.selected_cells(circuit.topologies(), TECHS):
        grid = parameters.axes(n, p)
        count = prod(map(len, parameters.extremes(grid).values()))
        assert count == 2 ** sum(len(opts) > 1 for opts in grid.values())
        if (n, p) in expanded_cells:
            total += count
        elif n in circuit.blocks():
            assert count == 4
    assert total == 14_448
    choices = list(parameters.combinations("ota_5t", "sky130", extremes_only=True))
    assert len(choices) == len({tuple(c.items()) for c in choices}) == 8
    assert dict(inp=3000, minp=14, mir=600, mmir=1, tail=3000, mtail=14) in choices
    assert {(c["inp"], c["minp"]) for c in choices} == {(600, 1), (3000, 14)}
    assert parameters.extremes({("v",): [(5,)]}) == {("v",): [(5,)]}


def test_boundary_sweep_reports_actual_checks_and_only_available_processes(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["sweep", "--extremes", "--readback-only", "--topology", "sky_at_0772",
                                      "--jobs", "1", "--out", str(tmp_path)])
    assert sweep.main() == 0
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["extremes"] and not summary["released_only"]
    assert summary["checks"] == ["generated"] and summary["classes"] == {"sky130": ["currentstage"]}
    assert summary["tested"] == 4 and summary["design_ids"] == 12
    with (tmp_path / "index.csv").open() as stream:
        row, = csv.DictReader(stream)
    assert row["planned"] == row["tested"] == row["generated"] == "4"
    assert row["drc_clean"] == row["lvs_clean"] == "0"
    assert row["grid"] == "64"
    assert row["source_sha256"] == circuit.source_hashes(circuit.topologies(), ["sky_at_0772"])["sky_at_0772"]


def test_sweep_rejects_source_change_during_run(tmp_path, monkeypatch):
    name = "sky_at_0772"
    snapshots = iter([{name: "before"}, {name: "after"}])
    monkeypatch.setattr(circuit, "source_hashes", lambda tree, names: next(snapshots))
    monkeypatch.setattr(sys, "argv", ["sweep", "--extremes", "--readback-only", "--topology", name,
                                      "--jobs", "1", "--out", str(tmp_path)])
    assert sweep.main() == 1
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["tested"] == 4 and not summary["clean"]
    assert summary["errors"] == 1 and summary["changed_sources"] == [name]


def test_unreleased_block_sweep_keeps_preview_provenance(tmp_path, monkeypatch):
    name = "blk_at_1182"
    if name not in circuit.pending_templates():
        pytest.skip("block preview is unavailable")
    with pytest.raises(ValueError, match="no template"):
        parameters.axes(name, "gf180mcu")
    monkeypatch.setattr(sys, "argv", ["sweep", "--extremes", "--readback-only", "--topology", name,
                                      "--jobs", "1", "--out", str(tmp_path)])
    assert sweep.main() == 0
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["template_preview"] and summary["tested"] == 4
    assert summary["classes"] == {"sky130": ["tuning"]}
    assert summary["design_ids"] == summary["released"] == 0


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_readback_measures_channels_even_when_the_cell_name_is_unchanged(tmp_path, tech):
    c = circuit.load("ota_5t", tech.name, next(parameters.combinations("ota_5t", tech.name)))
    gds = tmp_path / "altered.gds"
    info = layout.write_gds(c, tech, gds)
    lib = gdstk.read_gds(str(gds))
    cell = next(part for part in lib.cells if part.name.startswith("nmos_"))
    diff, = (p for p in cell.polygons if (p.layer, p.datatype) == tech.layers["diff"])
    diff.scale(1, 0.5)
    lib.write_gds(str(gds))
    with pytest.raises(ValueError, match="wrong channel dimensions"):
        parameters.check_readback(c, tech, gds, info)
    cell.remove(diff)
    lib.write_gds(str(gds))
    with pytest.raises(ValueError, match="wrong finger count"):
        parameters.check_readback(c, tech, gds, info)


def test_readback_requires_all_parts_of_split_capacitors(tmp_path):
    tech = TECHS["gf180mcu"]
    c = circuit.load("flying_cap_2to1", tech.name, dict(width=600, flypf=40, outpf=160))
    path = tmp_path / "split.gds"
    info = layout.write_gds(c, tech, path)
    parameters.check_readback(c, tech, path, info)
    lib = gdstk.read_gds(str(path))
    top, = lib.top_level()
    i = next(i for i, part in enumerate(info["instances"]) if part.get("kind") == "C")
    top.remove(top.references[i])
    info["instances"].pop(i)
    lib.write_gds(str(path))
    with pytest.raises(ValueError, match="incorrect passive"):
        parameters.check_readback(c, tech, path, info)


def test_variable_release_budgets_and_process_coverage():
    original = {"sky130", "gf180mcu", "freepdk45", "asap7"}
    budgets = {
        "pair_sum_7": dict.fromkeys(original, 144) | {"icsprout55": 32},
        "ag_quench": dict.fromkeys(original, 32) | {"icsprout55": 144},
        "sys_powergate_stack_88": dict.fromkeys(original, 12),
        "bank_rdac_matrix_24": dict.fromkeys(original, 24),
        "sky_at_0772": {"sky130": 12},
    }
    for name, expected in budgets.items():
        groups = parameters.release_map(circuit.topologies()[name], set(TECHS), {name})
        assert {(t, p): sum(map(len, g.values())) for (t, p), g in groups.items()} == {
            (name, p): count for p, count in expected.items()}
    with pytest.raises(ValueError, match="no released sizing"):
        parameters.axes("sky_at_0772", "gf180mcu")
    assert parameters.fast_lvs_supported("nested_miller")
    assert not parameters.fast_lvs_supported("lb_twostagea_a81_5")


def test_parameter_report_covers_original_4096_design_grids():
    with (Path(__file__).resolve().parents[1] / "docs/parameters.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    tree = circuit.topologies()
    original = {(p, n) for (n, p), count in circuit.release_cells().items()
                if p in {"sky130", "gf180mcu"} and count == 4096}
    assert len(rows) == len(original) == 120
    assert {(r["pdk"], r["topology"]) for r in rows} == original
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
    assert sum(int(r["grid"]) for r in rows) == 3_782_540


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_cached_landing_changes_and_array_roundtrip(tech, tmp_path):
    cache = layout.SweepCache()
    array = batch.BlockArray()
    total = 0
    for width in ((1, 4, 9) if tech.fin_pitch else (600, 1000, 2000)):
        sizes = (dict(inp=width, mir=5, tail=12, drive=9, sink=1, ccpf=1) if tech.fin_pitch
                 else dict(inp=width, mir=1500, tail=3000, drive=2500, sink=600, ccpf=1))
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
        c = circuit.load(name, tech.name, next(parameters.combinations(name, tech.name, preview=True)))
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
    for stem, _ in cases:
        assert stem.with_suffix(".lvsdb").read_bytes().startswith(b"#%lvsdb-klayout")
        assert b".SUBCKT OTA_5T " in stem.with_suffix(".extracted.cir").read_bytes()
