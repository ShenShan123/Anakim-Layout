"""Guard the extended search against changes to sizing, matching and the seed area."""

from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys

import pytest

from anakim_layout import actions, circuit, cli, layout, placement, plans
from anakim_layout.tech import TECHS
from anakim_layout.verification import batch, klayout, parameters
from benchmarks import compare_analog


def test_area_includes_ics55_metal_beyond_the_first_plate(tmp_path):
    sizes = dict(ccpf=.3, inp=1000, mir=500, tail=320, drive=500, sink=800)
    tech = TECHS["icsprout55"]
    c = circuit.load("miller_2stage", tech.name, sizes)
    plan = placement.select_plan(c, tech)
    info = layout.emit_gds(c, tech, tmp_path / "miller.gds", plan)
    assert min(span[0] for span in plan.channel.trunks.values()) < min(r.left for r in plan.rows)
    assert placement._routed_area(plan, tech) == info["width_nm"] * info["height_nm"]


@pytest.mark.parametrize("pdk, name, sizes, wire_nm", [
    ("sky130", "ota_5t", dict(inp=3000, mir=1800, tail=3000, minp=14, mmir=1, mtail=4), 334670),
    ("gf180mcu", "ag_sau_cfcc", dict(inp=800, mir=2600, tail=1000, drive=1000, sink=1300, ccpf=1), 886975),
    ("freepdk45", "miller_pass", dict(inp=250, mir=500, tail=650, drive=400, ccpf=.1), 154315),
    ("asap7", "dual_pnp", dict(rbk=120, biasw=3, branch=3), 157767),
    ("freepdk45", "dual_pnp", dict(rbk=120, biasw=200, branch=320), 575890),
])
def test_refinement_at_fixed_size(pdk, name, sizes, wire_nm, tmp_path):
    tech = TECHS[pdk]
    c = circuit.load(name, pdk, sizes)
    cache = layout.SweepCache()
    seed = placement.select_plan(c, tech, cache.plans, short_wires=True)
    before = plans.recipe(c, seed)
    refined = placement.select_plan(c, tech, cache.plans, refine_wires=True)
    assert plans.recipe(c, seed) == before
    assert refined.channel.length == wire_nm <= seed.channel.length
    assert placement.select_plan(c, tech, refine_wires=True) == refined
    assert placement.select_plan(c, tech, cache.plans, short_wires=True) == seed
    spec = plans.recipe(c, refined)
    assert plans.realize(c, tech, spec) == refined

    blocks = batch.BlockArray()
    records = []
    for label, plan in (("seed", seed), ("refined", refined)):
        path = tmp_path / f"{label}.gds"
        info = layout.emit_gds(c, tech, path, plan, cache=cache)
        parameters.check_readback(c, tech, path, info)
        actions.check_requirements(c, tech, plans.recipe(c, plan), info)
        assert placement._routed_area(plan, tech) == info["width_nm"] * info["height_nm"]
        records.append(info)
        blocks.add(path)  # Shared cell definitions must match byte for byte.
    old, new = records
    assert new["area_um2"] <= old["area_um2"]
    assert Counter((i["name"], i["cell"]) for i in old["instances"]) == Counter(
        (i["name"], i["cell"]) for i in new["instances"])
    if name == "ota_5t":
        assert spec["port_sides"] == {"IP": "west"}
        assert any(pair.get("pattern") == "ABBA" for pair in new["symmetry_pairs"])
    elif name == "ag_sau_cfcc":
        assert refined.offset_nm - seed.offset_nm == 3 * tech.slot
        assert before["mim_bottom"] == {"C26": "N9"} and spec["mim_bottom"] == {"C26": "OUT"}
    elif name == "miller_pass":
        assert refined.offset_nm - seed.offset_nm == tech.slot
    elif pdk == "freepdk45":
        # Only the order inside the PMOS bank changes in this single-row layout.
        assert not refined.upper and seed.channel.length == 577330
        assert new["area_um2"] == old["area_um2"]


def test_bank_order_preserves_device_groups_and_input_balance(tmp_path):
    tech = TECHS["gf180mcu"]
    c = circuit.load("ag_sau_cfcc", tech.name, dict(inp=800, mir=2600, tail=1000, drive=1000, sink=1300, ccpf=1))
    seed = placement.select_plan(c, tech)
    before = plans.recipe(c, seed)
    child = placement.refine_banks(c, tech, seed)
    after = plans.recipe(c, child)
    assert before == plans.recipe(c, seed)
    assert plans.realize(c, tech, after) == child
    assert child.channel.length == 903095 < seed.channel.length
    for side in ("lower", "upper"):
        for a, b in zip(before[side], after[side], strict=True):
            assert a["id"] == b["id"] and a["pairs"] == b["pairs"]
            if not a["bank"]:
                assert a == b
    for ch in (seed.channel, child.channel):
        assert sum(ch.net_length(n) for n in ch.trunks) == ch.length

    def signal_length(ch):
        return sum(ch.net_length(n) for n in ch.trunks if n not in ("VDD", "VSS"))

    def imbalance(ch):
        return abs(ch.net_length("IM") - ch.net_length("IP"))

    assert signal_length(child.channel) <= signal_length(seed.channel)
    assert imbalance(child.channel) <= imbalance(seed.channel)
    for name, plan in (("seed", seed), ("child", child)):
        path = tmp_path / f"{name}.gds"
        geometry = layout.emit_gds(c, tech, path, plan)
        parameters.check_readback(c, tech, path, geometry)
        assert geometry["width_nm"] * geometry["height_nm"] == placement._routed_area(seed, tech)

    # These devices have the same cell. A matching width cannot authorize a
    # duplicate, a split pair, a reversal, or a device from another body bank.
    for a, b in (("2", "4"), ("4", "8"), ("2", "7"), ("5", "1")):
        bad = deepcopy(after)
        group, = (g for g in bad["lower"] + bad["upper"] if g["bank"] == ["pmos", "VDD"])
        names = group["members"]
        if b in ("7", "1"):
            names[names.index(a)] = b
        else:
            i, j = names.index(a), names.index(b)
            names[i], names[j] = names[j], names[i]
        with pytest.raises(ValueError, match="bank order"):
            plans.realize(c, tech, bad)


@pytest.mark.parametrize("pdk, name", [
    ("sky130", "ai_pa"), ("gf180mcu", "flash_preamp_4b"), ("asap7", "string_tree_4b"),
])
def test_refinement_leaves_characterized_and_array_plans_intact(pdk, name):
    sizes = (placement._floorplan_constraints()[pdk][name]["sizes"] if name == "ai_pa"
             else next(parameters.combinations(name, pdk)))
    c = circuit.load(name, pdk, sizes)
    assert placement.select_plan(c, TECHS[pdk], refine_wires=True) == placement.select_plan(
        c, TECHS[pdk], short_wires=True)


def test_characterized_bank_order_replays_only_at_the_measured_sizes(tmp_path, monkeypatch):
    tech = TECHS["asap7"]
    folder = Path(__file__).resolve().parents[1] / "docs/analog/banks/asap7/opamp/ag_yan_az"
    saved = plans.read(folder / "plan.json")
    sizes = saved["inputs"]["sizes"]
    c = circuit.load("ag_yan_az", tech.name, sizes)
    plan = placement.select_plan(c, tech, refine_wires=True)
    assert plan == plans.restore(c, tech, saved, saved["inputs"])
    path = tmp_path / "amplifier.gds"
    layout.emit_gds(c, tech, path, plan)
    assert path.read_bytes() == (folder / "ag_yan_az.gds").read_bytes()
    assert plan.trunk_multipliers == {"VDD": 3, "VSS": 3}
    control = json.loads((folder.parents[2] / "supply-control.json").read_text())
    narrow = plans.realize(c, tech, dict(saved["placement"], trunk_multipliers={}))
    layout.emit_gds(c, tech, path, narrow)
    assert sha256(path.read_bytes()).hexdigest() == control["gds_sha256"]
    assert control["sizes"] == sizes and not control["passed"]
    ss, = (r for r in control["corners"] if r["corner"] == "SS")
    assert ss["phase_margin_deg"] < 45 and ss["gain_margin_db"] < 6
    rule = placement._floorplan_constraints()[tech.name][c.topology]
    stale = dict(rule, bank_order={"missing": ["1", "5"]})
    monkeypatch.setattr(placement, "_floorplan_constraints", lambda: {tech.name: {c.topology: stale}})
    with pytest.raises(ValueError, match="unknown transistor bank"):
        placement.select_plan(c, tech, refine_wires=True)
    # A different fixture bias can produce the very same device cells.
    other = circuit.load(c.topology, tech.name, dict(sizes, vb=.52))
    assert other.mos == c.mos and other.passives == c.passives
    assert not placement.select_plan(other, tech, refine_wires=True).trunk_multipliers


@pytest.mark.skipif(not klayout.available(), reason="requires KLayout")
def test_refined_plan_cli_and_replay(tmp_path, monkeypatch):
    original, replay = tmp_path / "original", tmp_path / "replay"
    args = ["anakim-layout", "--jobs", "1", "--topology", "dual_pnp", "--pdk", "asap7",
            "--refine-wires", "--out", str(original)]
    monkeypatch.setattr(sys, "argv", args)
    assert cli.main() == 0
    block = "asap7/bandgap/dual_pnp"
    path = original / block / "plan.json"
    saved = plans.read(path)
    assert saved["inputs"]["refine_wires"] and saved["inputs"]["short_wires"]
    bad = deepcopy(saved)
    bad["inputs"]["refine_wires"] = 1
    with pytest.raises(ValueError, match="invalid plan inputs"):
        plans.header(bad)
    args = ["anakim-layout", "--jobs", "1", "--replay", str(path), "--out", str(replay)]
    monkeypatch.setattr(sys, "argv", args + ["--refine-wires"])
    with pytest.raises(SystemExit):
        cli.main()
    monkeypatch.setattr(sys, "argv", args)
    assert cli.main() == 0
    for root in original, replay:
        summary = json.loads((root / "summary.json").read_text())
        assert summary["clean"] and summary["refine_wires"] and summary["short_wires"]
        assert json.loads((root / block / "result.json").read_text())["refine_wires"]
    assert path.read_bytes() == (replay / block / "plan.json").read_bytes()
    assert (original / block / "dual_pnp.gds").read_bytes() == (replay / block / "dual_pnp.gds").read_bytes()


def test_analog_comparison_covers_the_release():
    study = compare_analog.RELEASE.parent / "analog"
    layouts = compare_analog.read(study / "layouts.csv")
    previous = compare_analog.read(compare_analog.RELEASE / "previous.csv")
    old = {(r["pdk"], r["topology"]): r for r in previous}
    # This comparison used the four-process release before current_sum.
    source = [old.get((r["pdk"], r["topology"]), r)
              for r in compare_analog.read(compare_analog.RELEASE / "index.csv")
              if r["category"] in compare_analog.METRICS and r["pdk"] != "icsprout55" and r["topology"] != "current_sum"]
    archive = {r["design_id"]: r for r in source}
    assert len(layouts) == len(archive) == 357
    expected = {}
    for row in layouts:
        original = archive.pop(row["design_id"])
        assert row["compact_gds_sha256"] == original["gds_sha256"]
        assert row["drc_violations"] == "0" and row["lvs_clean"] == "True"
        assert float(row["refine_area_um2"]) <= float(row["short_area_um2"])
        assert int(row["refine_wire_nm"]) <= int(row["short_wire_nm"]) <= int(row["compact_wire_nm"])
        if original["pdk"] in ("gf180mcu", "sky130"):
            for corner in ("TT", "SS", "FF"):
                expected[row["design_id"], corner] = original
    assert sum(int(r["refine_wire_nm"]) < int(r["short_wire_nm"]) for r in layouts) == 295
    cases = compare_analog.read(study / "corners.csv")
    assert len(cases) == len(expected) == 675
    for row in cases:
        original = expected.pop((row["design_id"], row["corner"]))
        assert all(row[k] == original[k] for k in ("pdk", "category", "topology"))
        if original["representative"] == "True":
            assert row["reproduced"] == "True" and row["schematic"] == row["refine"] == "functional"
    functional = [r for r in cases if r["schematic"] == "functional"]
    assert len(functional) == 292
    assert [sum(r[m] == "functional" for r in functional) for m in compare_analog.MODES] == [264, 269, 272]
    assert all(r["refine"] == "functional" for r in functional if r["short"] == "functional")
