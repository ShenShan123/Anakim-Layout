"""Constrained channel paths, region ownership and optional mask experiments."""

from copy import deepcopy

import gdstk
import pytest

from anakim_layout import actions, build, circuit, layout, local_routing, maze, placement, plans
from anakim_layout.agents import Session, connectivity, interface, media, regions
from anakim_layout.tech import GF180, SKY130
from anakim_layout.verification import channel, klayout, parameters
from benchmarks.layout_tools import BANDGAP, FLASH, options


def bandgap(tech):
    sizes = (dict(rbk=50, kptat=4, biasw=3000, branch=3000) if tech == SKY130 else
             dict(rbk=120, kptat=24, biasw=2000, branch=1000))
    return circuit.load(BANDGAP, tech.name, sizes)


def test_maze_prefers_simple_exits_and_obeys_search_limits(monkeypatch):
    window = (0, 0, 100, 100)
    a, b = (10, 5), (10, 95)
    walls = [(-1, 20, 40, 30), (5, 60, 101, 70)]
    assert maze.find(a, (70, 90), window, [], 10)[1] == "L"
    assert maze.find(a, b, window, walls[:1], 10)[1] == "Z"
    path, method = maze.find(a, b, window, walls, 10)
    assert method == "A*" and len(path) == 6
    assert maze.find(a, b, window, walls[::-1], 10) == (path, method)
    with pytest.raises(ValueError, match="landing"):
        maze.find(a, b, window, [(0, 0, 30, 15)], 10)
    with pytest.raises(ValueError, match="window"):
        maze.find((-1, 5), b, window, walls, 10)
    with pytest.raises(ValueError, match="no path"):
        maze.find(a, b, window, [(-1, 20, 101, 30)], 10)
    monkeypatch.setattr(maze, "MAX_STEPS", 1)
    with pytest.raises(ValueError, match="limits"):
        maze.find(a, b, window, walls, 10)


@pytest.mark.parametrize("tech", [SKY130, GF180], ids=lambda t: t.name)
@pytest.mark.parametrize("kind", ["met2", "via2", "met3", "maze", "supply"])
def test_only_affected_shapes_change_and_replay(tmp_path, tech, kind):
    c = bandgap(tech)
    base = placement.select_plan(c, tech, short_wires=True)
    recipe = plans.recipe(c, base)
    design = circuit.Design("phase1", "bandgap", BANDGAP, tech.name, None, c.sizes)
    spec = dict(recipe, route_options=options(tech.name, kind))
    result = build._generate(design, tmp_path / "base", True, True, recipe=spec)
    record = plans.read(result.gds.with_name("plan.json"))
    assert record["version"] == 2
    assert plans.recipe(c, base) == recipe and not base.channel.detail
    replay = build._generate(design, tmp_path / "replay", True, True, replay=record)
    assert result.gds.read_bytes() == replay.gds.read_bytes()
    scene = media.Scene(media.Frame("id", result.gds, tech, record, result.record))
    assert not connectivity.trace(scene.top, tech, scene.route)["issues"]
    assert result.record["ports_nm"] == base.channel.labels
    measured = interface.measure(scene)
    constraints = dict(fixed_ports=list(c.ports), routing_keepouts=spec["route_options"].get("keepouts", []))
    assert not interface.violations(dict(constraints=constraints, locks=interface.bind(constraints, measured, "id")), scene)
    changed = record["routing"]["detail"]
    if kind == "supply":
        assert changed.keys() == {"VDD", "VSS"}
        assert all(d["pads_nm"] for d in changed.values())
        assert base.channel.length == result.record["routing_length_nm"]
    else:
        net, = changed
        info = scene.net(net)
        if kind == "maze":
            assert info["methods"] == ["A*"]
        assert "trunk_nm" not in info and info["via_count"] == len(changed[net]["cuts_nm"])
        assert base.channel.length < result.record["routing_length_nm"]
    selected = plans.restore(c, tech, record, record["inputs"])
    for net in base.channel.trunks.keys() - changed.keys():
        assert list(base.channel.rectangles(net, tech)) == list(selected.channel.rectangles(net, tech))
    with pytest.raises(ValueError, match="version"):
        plans.header(dict(record, version=1))
    bad = deepcopy(record)
    next(iter(bad["routing"]["detail"].values()))["cuts_nm"].pop()
    with pytest.raises(ValueError, match="routing"):
        plans.restore(c, tech, bad, record["inputs"])
    scene.top.remove(scene.top.polygons[0])
    path = tmp_path / "missing.gds"
    lib = gdstk.Library(unit=1e-9, precision=1e-9)
    lib.add(scene.top, *scene.top.dependencies(True))
    lib.write_gds(path)
    with pytest.raises(ValueError):
        channel.check(path, tech, selected)


def test_actual_displaced_fixed_exit_and_blocked_landing(tmp_path):
    c, tech = bandgap(SKY130), SKY130
    s = placement.select_plan(c, tech, short_wires=True)
    spec = plans.recipe(c, s)
    move = dict(action="set_port_side", net="E1", side="west")
    child = actions.apply(c, tech, spec, move)
    assert plans.realize(c, tech, child).channel.labels["SUM"] != s.channel.labels["SUM"]
    child["route_options"] = dict(ports_nm=dict(SUM=[165, 37360]))
    fixed = plans.realize(c, tech, child)
    assert fixed.channel.labels["SUM"] == s.channel.labels["SUM"]
    assert fixed.channel.detail["SUM"]["methods"] == ["L"]
    path = tmp_path / "fixed.gds"
    geom = layout.emit_gds(c, tech, path, fixed)
    parameters.check_readback(c, tech, path, geom)
    channel.check(path, tech, fixed)
    for opts in (dict(keepouts=[dict(layer="met2", rect_nm=[0, 35605, 330, 35885])]),
                 dict(keepouts=[dict(layer="met1", rect_nm=[0, 0, 10, 10])]),
                 dict(ports_nm=dict(SUM=[165, 37362])), dict(ports_nm=dict(SUM=[170, 37360])),
                 dict(supply_vias=1), dict(paths_nm=[]), {}):
        with pytest.raises(ValueError):
            plans.realize(c, tech, dict(spec, route_options=opts))


def test_flash_stage_private_routing_and_stale_interface():
    c = circuit.load(FLASH, "sky130", dict(width=3000, mir=2300, rk=8))
    base = placement.select_plan(c, SKY130)
    spec = plans.recipe(c, base)
    constraints = dict(local_routing=True, array_edits=True, routing_keepouts=options("sky130", "stage")["keepouts"])
    region = regions.describe(c, SKY130, spec, "1", constraints)
    assert region["boundary_pins"] and all(region["blocked"].values())
    assert "HIGH1" in region["private_nets"] and "VDD" not in region["private_nets"]
    action = region["action"]
    manifest = dict(constraints=constraints)
    edited = regions.apply(c, spec, action, manifest)
    routed = plans.realize(c, SKY130, edited)
    assert routed.channel.detail.keys() == {"HIGH1"}
    assert len(base.channel.labels) == 385 and base.channel.labels == routed.channel.labels
    moved = actions.apply(c, SKY130, spec, dict(action="swap_stages", stages=["1", "2"]))
    with pytest.raises(actions.ActionError, match="stale"):
        regions.apply(c, moved, action, manifest)
    with pytest.raises(ValueError, match="outside stage"):
        local_routing.repair(c, SKY130, base, dict(options("sky130", "stage"), stage="2"))


@pytest.mark.parametrize("tech", [SKY130, GF180], ids=lambda t: t.name)
@pytest.mark.parametrize("name", ["ota_5t", "source_degenerated"])
def test_alternating_rows_keep_four_fingers_and_centroids(tmp_path, tech, name):
    sizes = dict(inp=3000, mir=1400, tail=2300, minp=4, mmir=1, mtail=1, vb=.55)
    c = circuit.load(name, tech.name, sizes)
    s = placement.select_plan(c, tech)
    spec = plans.alternating_recipe(c, tech, s)
    design = circuit.Design("phase1", "ota", name, tech.name, None, sizes)
    r = build._generate(design, tmp_path, True, False, recipe=spec)
    plan = plans.read(r.gds.with_name("plan.json"))
    scene = media.Scene(media.Frame("grid", r.gds, tech, plan, r.record))
    pair, = [p for group in scene.groups for p in scene.pair_measurements(group) if p.get("pattern")]
    assert pair["pattern"] == "ABBA/BAAB"
    assert pair["centroids_nm"]["1"] == pair["centroids_nm"]["2"]
    for points in pair["gate_centers_nm"].values():
        assert len(points) == 4 and len({y for x, y in points}) == 2
    assert plan["version"] == 2 and plans.restore(c, tech, plan, plan["inputs"]).alternating
    assert not s.alternating


@pytest.mark.skipif(not klayout.available(), reason="requires KLayout")
def test_repair_blocked_baseline_through_session(tmp_path):
    s = Session(tmp_path / "worker")
    start = s.request(dict(op="start", pdk="sky130", topology=BANDGAP, views=[],
                           design_id="004cf04adea6ce5ff3f0fec49d8a618446eb59c12dbe7a85ffc1340fccc3f400",
                           constraints=dict(fixed_ports=bandgap(SKY130).ports, local_routing=True,
                                            routing_keepouts=options("sky130", "maze")["keepouts"])))
    assert start["fallback"] and not start["best"]
    action = dict(action="route_local")
    assert action in start["actions"]
    invalid, trial = s.propose(start["fallback"], [dict(action, paths_nm=[]), action])["trials"]
    assert invalid["status"] == "rejected" and trial["changed_nets"] == ["OUT"]
    assert not trial["violations"]
    child = trial["candidate"]
    assert s.evaluate(child)["qualified"]
    info = s.inspect(child, net="OUT", connectivity=True, views=[])
    assert info["net"]["methods"] == ["A*"] and not info["connectivity"]["issues"]
    assert s.promote(child, None)["promoted"]
    assert Session(s.root).request(dict(op="inspect"))["best"] == child


def test_route_windows_and_disabled_actions():
    c = bandgap(SKY130)
    selected = placement.select_plan(c, SKY130, short_wires=True)
    spec = plans.recipe(c, selected)
    port = dict(point_nm=[165, 35745], access_nm=[0, 35605, 330, 35885])
    manifest = dict(constraints={}, locks=dict(ports={"OUT": port}))
    action = dict(action="route_local")
    assert regions.menu(spec, manifest["constraints"]) == []
    with pytest.raises(actions.ActionError, match="unavailable"):
        regions.apply(c, spec, action, manifest)
    for window in ([35595, 35595], [0, 35455, 330, 35735]):
        manifest["constraints"] = dict(local_routing=True, port_windows_nm=dict(OUT=window))
        changed = regions.apply(c, spec, action, manifest)
        routed = plans.realize(c, SKY130, changed)
        assert routed.channel.labels["OUT"] == (890, 155)
    manifest["constraints"]["port_windows_nm"]["OUT"] = [0, 0, 900, 900]
    with pytest.raises(actions.ActionError, match="exceeds"):
        regions.apply(c, spec, action, manifest)


def test_two_blocked_nets_retry_from_clean_parent(monkeypatch):
    c = bandgap(SKY130)
    base = placement.select_plan(c, SKY130, short_wires=True)
    blocked = options("sky130", "met2")["keepouts"] + options("sky130", "met3")["keepouts"]
    original = local_routing._reroute
    attempts = []

    def conflict_once(tech, channel, net, *args):
        attempts.append((net, list(channel.detail)))
        if len(attempts) == 2:
            raise ValueError("first path blocks the second")
        return original(tech, channel, net, *args)

    monkeypatch.setattr(local_routing, "_reroute", conflict_once)
    repaired = local_routing.repair(c, SKY130, base, dict(keepouts=blocked))
    assert attempts == [("OUT", []), ("SUM", ["OUT"]), ("SUM", []), ("OUT", ["SUM"])]
    assert repaired.detail.keys() == {"OUT", "SUM"} and not base.channel.detail


def test_published_results_cover_independent_route_and_device_cases():
    import csv
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "docs/agents/layout-tools.csv"
    with path.open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 70 and len({r["gds_sha256"] for r in rows}) == 26
    for r in rows:
        assert int(r["drc_rules"]) == klayout.RULE_COUNTS[r["pdk"]]
        assert r["lvs"] == "True" and r["drc_violations"] == "0"
        if r["topology"] == FLASH:
            assert r["changed_nets"] == ("HIGH1" if r["variant"] == "stage" else "")
            continue
        assert r["pre_functionality"] == r["post_functionality"] == "functional"
        assert int(r["wire_r"]) > 0 and int(r["wire_c"]) > 0
        if r["topology"] == BANDGAP:
            assert r["design_id"] and int(r["distributed_nets"]) == 9
        else:
            assert int(r["fingers"]) == 11 and float(r["centroid_distance_um"]) == 0
            assert r["gate_order"] == ("ABBA/BAAB" if r["variant"] == "alternating" else "AABBBBAA")
            assert r["sources"] == ("SRC SRC" if r["topology"] == "ota_5t" else "S1 S2")
    for tech in (SKY130, GF180):
        for corner in ("TT", "SS", "FF"):
            group = {r["variant"]: r for r in rows if r["pdk"] == tech.name and r["corner"] == corner
                     and r["topology"] == BANDGAP}
            assert group.keys() == {"straight", "exit", "met2", "met3", "via2", "maze", "supply"}
            for key in ("design_id", "condition_id", "area_um2", "pre_ref_v"):
                assert len({r[key] for r in group.values()}) == 1
            a, b = group["straight"], group["supply"]
            assert int(b["extra_vias"]) > 0 and float(b["vdd_r_ohm"]) < float(a["vdd_r_ohm"])
            assert float(b["vdd_ff"]) > float(a["vdd_ff"])
    with path.with_name("flash-regions.csv").open() as stream:
        dc = list(csv.DictReader(stream))
    assert len(dc) == 12
    for item in (r for r in rows if r["topology"] == FLASH):
        points = [r for r in dc if r["gds_sha256"] == item["gds_sha256"]]
        assert {r["corner"] for r in points} == {"TT", "SS", "FF"}
        for r in points:
            assert r["variant"] == item["variant"] and r["design_id"] == item["design_id"]
            assert r["reproduced"] == "True" and r["pre_functionality"] == r["post_functionality"] == "functional"
            assert int(r["distributed_nets"]) == 1023 and int(r["wire_r"]) and int(r["wire_c"])
