"""Check placement at fixed sizes and the electrical evidence for the optimized examples."""

from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path

import pytest

from anakim_layout import build, circuit, layout, placement, reference
from anakim_layout.tech import TECHS
from anakim_layout.verification import batch, parameters, postlayout


DOCS = Path(__file__).resolve().parents[1] / "docs"
STUDY = DOCS / "optimized"
ORIGINAL = {("n_latch", "sky130"), ("tg_mux", "gf180mcu"), ("sky_at_1197", "sky130")}


def read(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def test_optimized_selection_is_scoped_and_rejects_missing_designs(monkeypatch):
    def example(pdk, design_id):
        return circuit.Design("phase5", "mux", "tg_mux", pdk, design_id, {}, {"TT": "functional"})

    rows = [example(pdk, key) for pdk in TECHS for key in ("a", "b")]
    monkeypatch.setattr(circuit, "released", lambda *args: rows)
    monkeypatch.setattr(circuit, "release_cells", lambda: {("tg_mux", pdk): 2 for pdk in TECHS})
    args = "mux", {"tg_mux"}, set(TECHS)
    assert all(r.design_id == "a" for r in build.select(*args))
    opt = {("tg_mux", "gf180mcu"): "b"}
    choices = build.select(*args, preferred=opt)
    assert {r.pdk: r.design_id for r in choices} == {"gf180mcu": "b", "sky130": "a", "freepdk45": "a", "asap7": "a"}
    with pytest.raises(ValueError, match="no matching design"):
        build.select(*args, preferred={("tg_mux", "gf180mcu"): "missing"})


@pytest.mark.parametrize("name,pdk", [("n_latch", "sky130"), ("tg_mux", "gf180mcu"), ("sky_at_1197", "sky130")])
def test_short_wires_at_fixed_design(name, pdk, tmp_path):
    profile = build.optimized_designs()
    design, = build.select(circuit.topologies()[name], {name}, {pdk}, preferred=profile)
    assert design.design_id == profile[name, pdk] and set(design.corners.values()) == {"functional"}
    c = circuit.load(name, pdk, design.sizes)
    tech = TECHS[pdk]
    cache = layout.SweepCache()
    compact, refined, independent = (tmp_path / f"{stem}.gds" for stem in ("base", "short", "independent"))
    before = layout.write_gds(c, tech, compact, cache=cache)
    after = layout.write_gds(c, tech, refined, cache=cache, short_wires=True)
    layout.write_gds(c, tech, independent, short_wires=True)
    reference.check_instances(c)
    parameters.check_readback(c, tech, refined, after)
    assert refined.read_bytes() == independent.read_bytes()
    entry, = (r for r in read(STUDY / "index.csv") if r["design_id"] == design.design_id)
    assert sha256(refined.read_bytes()).hexdigest() == entry["gds_sha256"]
    assert after["routing_length_nm"] <= before["routing_length_nm"]
    assert after["area_um2"] <= before["area_um2"] * 1.02
    # BlockArray compares the binary GDS definitions of every reused cell.
    blocks = batch.BlockArray()
    blocks.add(compact)
    blocks.add(refined)
    original = Counter((i["name"], i["cell"]) for i in before["instances"])
    updated = Counter((i["name"], i["cell"]) for i in after["instances"])
    if name == "sky_at_1197":
        # Adjacent pairs leave a narrower, taller bay for the three 1 pF capacitors.
        caps = {"C36", "C37", "C38"}
        assert original - updated == Counter((n, "mimcap_2x1_15625x15620") for n in caps)
        assert updated - original == Counter((n, "mimcap_2x1_13410x18195") for n in caps)
        for info in (before, after):
            for i in info["instances"]:
                if i["name"] in caps:
                    assert i["units"] == 2 and i["nominal"] == 1e-12
                    assert abs(i["drawn"] / i["nominal"] - 1) < 4e-6
    else:
        assert updated == original
    assert {(p["left"], p["right"]) for p in before["symmetry_pairs"]} == {
        (p["left"], p["right"]) for p in after["symmetry_pairs"]}
    if name == "sky_at_1197":
        assert before["mim_bottom"] == {"C36": "VOUT1", "C37": "VOUT1", "C38": "N31"}
        assert after["mim_bottom"] == {"C36": "VSS", "C37": "VOUT1", "C38": "N24"}
        assert after["routing_length_nm"] < .90 * before["routing_length_nm"]
    elif name == "n_latch":
        assert after["routing_length_nm"] < before["routing_length_nm"]
        assert after["area_um2"] < before["area_um2"]
    else:
        assert compact.read_bytes() == refined.read_bytes()


def test_paired_capacitor_plates_change_together(tmp_path):
    c = circuit.load("n_latch", "sky130", dict(width=1100, rlk=80, rtk=16, cff=64))
    path = tmp_path / "pair.gds"
    tech = TECHS[c.pdk]
    info = layout.write_gds(c, tech, path, short_wires=True)
    parameters.check_readback(c, tech, path, info)
    assert info["mim_bottom"] == {"CP": "VDD", "CM": "VDD"}
    assert [(p.a, p.b) for p in c.passives if p.kind == "C"] == [("OP", "VDD"), ("OM", "VDD")]


@pytest.mark.parametrize("name,cat", [("ai_pa", "pa"), ("ai_vco", "vco")])
def test_optimized_rf_geometry_and_corners(name, cat, tmp_path):
    profile = build.optimized_designs()
    assert set(profile) == ORIGINAL | {("ai_pa", "sky130"), ("ai_vco", "sky130")}
    design, = build.select(cat, {name}, {"sky130"}, preferred=profile)
    c = circuit.load(name, design.pdk, design.sizes)
    tech = TECHS[c.pdk]
    compact, refined = tmp_path / "base.gds", tmp_path / "refined.gds"
    before = layout.write_gds(c, tech, compact)
    after = layout.write_gds(c, tech, refined, short_wires=True)
    parameters.check_readback(c, tech, refined, after)
    assert after["area_um2"] <= before["area_um2"] * 1.02
    assert after["routing_length_nm"] <= before["routing_length_nm"]
    if name == "ai_pa":
        _, channel = placement.plan(c, tech, short_wires=True)
        assert channel.trunks["VSS"][3] == 3 * tech.trunk
        assert all(channel.trunks[f"PNET{i}"][3] == 4 * tech.trunk for i in (7, 8, 15, 16))
        assert len(after["symmetry_pairs"]) == 6
    root = DOCS / "release"
    entry, = (r for r in read(root / "optimized.csv") if r["topology"] == name)
    assert design.design_id == profile[name, "sky130"] == entry["design_id"]
    assert sha256(refined.read_bytes()).hexdigest() == entry["gds_sha256"]
    grid, = (r for r in read(root / "rf-grid.csv") if r["topology"] == name)
    assert grid["grid"] == grid["tested"] == grid["drc_clean"] == grid["lvs_clean"] == "64"
    results = [r for r in read(root / "radio.csv") if r["topology"] == name and r["selection"] == "optimized"]
    assert [r["corner"] for r in results] == list(postlayout.CORNERS)
    for r in results:
        assert r["gds_sha256"] == entry["gds_sha256"] and r["design_id"] == entry["design_id"]
        assert r["release_functionality"] == r["pre_functionality"] == r["post_functionality"] == "functional"
        assert not r["lumped_nets"]
        if name == "ai_pa":
            assert min(float(r[k]) for k in ("post_tone1_v", "post_tone2_v")) >= .0005
        else:
            assert float(r["post_frequency_hi_hz"]) > float(r["post_frequency_lo_hz"]) > 0


def test_characterized_layout_rejects_stale_groups_and_nets(monkeypatch):
    c = circuit.load("sky_at_1197", "sky130", dict(width=750, mir=750))
    tech = TECHS[c.pdk]
    rule = placement._floorplan_constraints()[c.pdk][c.topology]
    cache = {}
    for change, error in ((dict(lower=["C36"] * len(rule["lower"])), "groups"),
                          (dict(mim_bottom={"C36": "missing"}), "plate connections")):
        options = {c.pdk: {c.topology: dict(rule, **change)}}
        monkeypatch.setattr(placement, "_floorplan_constraints", lambda: options)
        with pytest.raises(ValueError, match=error):
            placement.plan(c, tech, cache, short_wires=True)


def test_optimized_representatives_and_corners():
    base = {(r["topology"], r["pdk"]): r for r in read(DOCS / "expanded/index.csv") if r["representative"] == "True"}
    entries = {(r["topology"], r["pdk"]): r for r in read(STUDY / "index.csv")}
    choices = {k: v for k, v in build.optimized_designs().items() if k in ORIGINAL}
    assert len(entries) == 57 and entries.keys() == base.keys()
    assert {k: r["design_id"] for k, r in entries.items() if base[k] != r} == choices
    summary = json.loads((STUDY / "summary.json").read_text())
    assert summary["clean"] and summary["passed"] == summary["layouts"] == len(entries)
    assert summary["optimized"] == {f"{p}/{n}": key for (n, p), key in choices.items()}
    assert all(r["drc_clean"] == r["lvs_clean"] == "True" and r["drc_violations"] == "0" for r in entries.values())

    results = read(STUDY / "results.csv")
    expected = {(r["design_id"], c) for r in entries.values() for c in postlayout.CORNERS}
    assert {(r["design_id"], r["corner"]) for r in results} == expected
    sim = json.loads((STUDY / "simulation.json").read_text())
    assert len(results) == sim["comparisons"] == sim["reproduced"] == 171
    assert sim["retained_function"] == sim["pre_functional"] == sim["post_functional"] == 165
    assert sim["lost_function"] == sim["missed_comparisons"] == 0
    for r in results:
        entry = entries[r["topology"], r["pdk"]]
        assert r["design_id"] == entry["design_id"] and r["gds_sha256"] == entry["gds_sha256"]
        assert r["release_functionality"] == r["pre_functionality"] == r["post_functionality"]
        assert (r["post_functionality"] == "functional") == (r["topology"] not in ("sky_at_3484", "sky_at_1154"))
        assert r["reproduced"] == "True" and r["lost_function"] == "False" and not r["lumped_nets"]
    refined = read(STUDY / "refined.csv")

    def keys(rows):
        return {(r["gds_sha256"], r["condition_id"]) for r in rows}

    assert len(refined) == 15
    assert keys(refined) == keys(r for r in results if r["category"] in ("comparator", "mux", "lcstage"))
    assert all(r["refined"] == r["reproduced"] == "True" and r["post_functionality"] == "functional" for r in refined)
    extra = read(STUDY / "alternatives.csv")
    assert len(extra) == 6 and keys(extra).isdisjoint(keys(results))
    assert all(r["drc_clean"] == r["lvs_clean"] == "True" and r["post_functionality"] == "functional" for r in extra)


def test_optimized_metrics_at_fixed_size():
    fixed = read(STUDY / "fixed_size.csv")
    assert len(fixed) == 9
    assert {(r["design_id"], r["corner"]) for r in fixed} == {
        (build.optimized_designs()[k], c) for k in ORIGINAL for c in postlayout.CORNERS}
    details = {(r["design_id"], r["corner"]): r for family in ("comparator", "mux", "lcstage")
               for r in read(STUDY / f"{family}.csv")}
    for r in fixed:
        actual = details[r["design_id"], r["corner"]]
        assert r["condition_id"] == actual["condition_id"] and r["optimized_gds_sha256"] == actual["gds_sha256"]
        assert r["schematic"] == actual["pre_" + r["metric"]]
        assert r["optimized_post"] == actual["post_" + r["metric"]]
        for field in ("optimized_post", "refined_post"):
            value = float(r[field])
            if r["topology"] == "n_latch":
                assert value >= .36
            elif r["topology"] == "tg_mux":
                assert value <= .264
            else:
                assert value <= -.01
                if r["corner"] == "TT":
                    assert abs(float(r["compact_post"])) < .01


def test_optimized_grids_have_complete_batch_coverage():
    grids = read(STUDY / "grids.csv")
    batches = list(map(json.loads, (STUDY / "batches.jsonl").read_text().splitlines()))
    assert {(r["topology"], r["pdk"]) for r in grids} == ORIGINAL
    assert sum(b["count"] for b in batches) == 8256
    for r in grids:
        offset = 0
        for batch_row in batches:
            if (batch_row["topology"], batch_row["pdk"]) == (r["topology"], r["pdk"]):
                assert not batch_row["failures"] and batch_row["offset"] == offset
                assert all(batch_row["checks"][k] == batch_row["count"] for k in ("generated", "drc_clean", "lvs_clean"))
                offset += batch_row["count"]
        assert all(int(r[k]) == offset for k in ("grid", "planned", "tested", "generated", "drc_clean", "lvs_clean"))
        assert offset == sum(1 for _ in parameters.combinations(r["topology"], r["pdk"]))


def test_lc_control_experiment():
    from benchmarks import lc_response

    sweep = ["tran", "1n", "500n", "0", "1n", "UIC"]
    original = lc_response.STIMULUS + "\n" + " ".join(sweep)
    assert "tran 1n 20000n 0 1n UIC" in lc_response.extend(original, sweep, "pulse")
    with pytest.raises(ValueError, match="startup bench"):
        lc_response.extend(original.replace("100n", "150n"), sweep, "held")
    cases = read(STUDY / "response.csv")
    stats = {r["corner"]: r for r in read(STUDY / "lcstage.csv")}
    assert len(cases) == 36
    for r in cases:
        assert stats[r["corner"]]["gds_sha256"] == r["gds_sha256"]
        assert stats[r["corner"]]["condition_id"] == r["condition_id"]
        assert float(r["initial_minus_held_v"]) == 0
        if r["mode"] == "pulse":
            assert float(r["before_minus_held_v"]) == 0
            if r["side"] == "post":
                assert float(r["high_minus_held_v"]) < -.009
                assert float(r["high2_minus_held_v"]) < -.009
                assert abs(float(r["return2_minus_held_v"])) < .0001
        if r["mode"] == "step" and float(r["max_step_s"]) == 1e-9:
            measured = (float(r["late_v"]) - float(r["initial_v"])) / .9
            assert measured == pytest.approx(float(stats[r["corner"]][r["side"] + "_control_gain"]), abs=1e-6)
