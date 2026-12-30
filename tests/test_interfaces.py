"""Pin and group constraints, actual channel contacts and replay checks."""

from copy import deepcopy
from hashlib import sha256

import gdstk
import pytest

from anakim_layout import circuit, layout, placement, plans
from anakim_layout.agents import Session, connectivity, interface, media, policy, review
from anakim_layout.tech import ICS55, TECHS
from anakim_layout.verification import controls, klayout


def scene(tmp_path, network, tech, route, name="baseline"):
    path = tmp_path / (name + ".gds")
    geom = layout.emit_gds(network, tech, path, route)
    plan = plans.snapshot(network, route, dict(pdk=tech.name, topology=network.topology),
                          sha256(path.read_bytes()).hexdigest())
    return media.Scene(media.Frame(name, path, tech, plan, geom))


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_top_cell_paths_from_real_open_and_short_controls(tmp_path, tech):
    c = circuit.load("dual_stage", tech.name, dict(width=4 if tech.fin_pitch else 2000, rtk=8, rlk=16))
    base = scene(tmp_path, c, tech, placement.select_plan(c, tech))
    assert not connectivity.trace(base.top, tech, base.route)["issues"]
    assert interface.measure(base)["ports"].keys() == set(c.ports)
    for fault in ("open", "short", "swapped_inputs"):
        lib = gdstk.read_gds(base.frame.gds)
        controls.channel_fault(lib, tech, fault)
        path = tmp_path / (fault + ".gds")
        lib.write_gds(path)
        top, = gdstk.read_gds(path, unit=1e-9).top_level()
        data = connectivity.trace(top, tech, base.route)
        if fault == "short":
            issue, = data["issues"]
            assert issue["kind"] == "short" and set(issue["nets"]) == {"IM", "IP"}
            layers = [data["shapes"][key]["layer"] for key in issue["path"]]
            assert layers[:2] == ["met2", "via1"] and layers[-2:] == ["via1", "met2"]
            assert "met1" in layers
        elif fault == "open":
            issue, = data["issues"]
            assert issue["kind"] == "open" and issue["net"] == "IP" and len(issue["components"]) > 1
        else:
            assert {r["kind"] for r in data["issues"]} == {"label_mismatch"}


def test_same_text_on_separate_components_and_crossing_without_cut():
    cell = gdstk.Cell("FAULT")
    for x in (0, 200):
        cell.add(gdstk.rectangle((x, 0), (x+100, 100), layer=ICS55.layers["met2"][0],
                                  datatype=ICS55.layers["met2"][1]))
        cell.add(gdstk.Label("OUT", (x+50, 50), layer=ICS55.layers["label"][0], texttype=ICS55.layers["label"][1]))
    cell.add(gdstk.rectangle((0, 30), (300, 70), layer=ICS55.layers["met3"][0], datatype=ICS55.layers["met3"][1]))
    result = connectivity.trace(cell, ICS55, dict(trunks_nm={}, ports_nm={"OUT": [50, 50]}))
    assert len(result["components"]) == 3
    assert result["issues"] == [dict(kind="open", net="OUT", components=[0, 1])]


def test_access_and_keepouts_follow_gds_bounds(tmp_path):
    c = circuit.load("ota_5t", ICS55.name, dict(inp=1000, mir=800, tail=500, minp=1, mmir=1, mtail=1))
    base = scene(tmp_path, c, ICS55, placement.select_plan(c, ICS55))
    data = interface.measure(base)
    out = data["ports"]["OUT"]
    x0, y0 = data["outline"]["origin_nm"]
    x, y = base.route["ports_nm"]["OUT"]
    assert out["point_nm"] == [x-x0, y-y0]
    left, low, right, high = out["access_nm"]
    assert left < x-x0 < right and low < y-y0 < high
    for window in ([y-y0, y-y0], out["access_nm"]):
        options = dict(port_windows_nm=dict(OUT=window))
        interface.validate(options, c, ICS55)
        manifest = dict(constraints=options, locks=interface.bind(options, data, "base"))
        assert not interface.violations(manifest, base)
        options["port_windows_nm"]["OUT"] = [0, 10]
        problem, = interface.violations(manifest, base)
        assert problem["rule"] == "port_window" and problem["target"] == "OUT"
    options = dict(routing_keepouts=[dict(layer="met2", rect_nm=out["access_nm"])])
    manifest = dict(constraints=options, locks=interface.bind(options, data, "base"))
    hit, = interface.violations(manifest, base)
    assert hit["target"] == "OUT" and hit["overlap_nm"] == out["access_nm"]
    options["routing_keepouts"][0]["rect_nm"] = [left, high, right, high + ICS55.grid]
    assert not interface.violations(manifest, base)
    for layer in ("via2", "met3"):
        p = next(p for p in base.top.polygons if (p.layer, p.datatype) == ICS55.layers[layer])
        rect = [round(v)-off for xy in p.bounding_box() for v, off in zip(xy, (x0, y0))]
        options["routing_keepouts"] = [dict(layer=layer, rect_nm=rect)]
        assert any(r["layer"] == layer for r in interface.violations(manifest, base))


@pytest.mark.parametrize("opts", [
    dict(lock_baseline="best"), dict(fixed_ports=["X"]), dict(fixed_ports=["OUT", "OUT"]),
    dict(locked_groups="X"), dict(port_windows_nm={"OUT": [False, 30]}),
    dict(port_windows_nm={"OUT": [10, 5]}), dict(port_windows_nm={"OUT": [1, 2]}),
    dict(port_windows_nm={"OUT": [0, 10]}, fixed_ports=["OUT"]),
    dict(routing_keepouts=[dict(layer="met1", rect_nm=[0, 0, 10, 10])]),
    dict(routing_keepouts=[dict(layer="via2", rect_nm=[0, 0, 10, 0])]),
])
def test_invalid_requirements(opts):
    c = circuit.Circuit("block", "ota", ICS55.name, {}, ports=["OUT"])
    with pytest.raises(ValueError):
        interface.validate(opts, c, ICS55)


def test_split_locks_follow_devices_and_ignore_shared_tap_names():
    groups = {k: dict(members={name: {}, "VSS_TAP": {}}) for k, name in zip("abc", ["C1", "C1", "C2"])}
    locks = interface.bind(dict(locked_groups=["a"]), dict(groups=groups), "compact")
    assert set(locks["groups"]) == {"a", "b"}


@pytest.mark.skipif(not klayout.available(), reason="requires KLayout")
def test_ics55_locked_group_and_indirect_port_motion(tmp_path):
    s = Session(tmp_path / "worker")
    opts = dict(pdk=ICS55.name, topology="folded_cascode", views=[],
                design_id="0faa119eb9b64256c3fe3f57470cc743f94f14979687aaf506512e50fa43daa4")
    bad = s.request(dict(op="start", constraints=dict(locked_groups=["stale"]), **opts))
    assert bad["status"] == "rejected" and not s.root.exists()
    locked = "a65650f12f8ed22a6e43e930736b3adfc86bd19072f215d7fae477d2a5772b27"
    start = s.request(dict(op="start", constraints=dict(lock_baseline="compact", locked_groups=[locked],
                           fixed_ports=["IP", "VSS", "VDD"], max_area_growth=0), **opts))
    assert start["status"] == "pass", start
    anchor = start["baselines"]["compact"]
    assert start["locks"]["candidate"] == anchor
    assert start["record"]["physical"]["interface_violations"] == []
    menu = start["actions"]
    assert all(a.get("group") != locked and a.get("net") != "VDD" for a in menu)
    change, = [a for a in menu if a["action"] == "set_bank"]
    up = dict(action="shift_upper", slots=1)
    trials = [dict(change, group=locked), dict(action="set_port_side", net="IP", side="east"), up, change]
    direct, port, indirect, legal = s.propose(anchor, trials)["trials"]
    assert direct["status"] == port["status"] == "rejected"
    assert direct["target"] == locked and port["target"] == "IP"
    assert indirect["status"] == "routed"
    assert any(v["rule"] == "fixed_port" and any(v["delta_nm"]) for v in indirect["violations"])
    assert s.request(dict(op="evaluate", candidate=indirect["candidate"]))["status"] == "rejected"
    assert legal["status"] == "routed" and not legal["violations"]
    child = legal["candidate"]
    comparison = s.compare(anchor, child, images=False)["movement"]
    assert comparison["outline"]["delta_nm"] == [0, 0]
    assert comparison["ports"]["IP"]["delta_nm"] == [0, 0]
    assert comparison["ports"]["OUT"]["delta_nm"] != [0, 0]
    assert set(comparison["groups"]) == {change["group"]}
    s = Session(s.root)
    info = s.inspect(child, net="IP", views=[], connectivity=True)
    assert info["net"]["terminals"] and not info["connectivity"]["issues"]
    result = s.evaluate(child)
    assert result["status"] == "pass" and result["qualified"]
    stale = deepcopy(result["record"])
    del stale["physical"]["interface_violations"]
    assert not policy.qualified(stale, s.manifest)
    assert s.promote(child, anchor)["promoted"]
    assert s.inspect()["locks"] == start["locks"]
    output = tmp_path / "review.html"
    review.export(s, output)
    html = output.read_text()
    assert child in html and "/*DATA*/" not in html and "script src=" not in html
    with pytest.raises(FileExistsError):
        review.export(s, output)
    record = s.store.state()["candidates"][child]["physical"]
    lib = gdstk.read_gds(s.root / record["directory"] / "folded_cascode.gds")
    controls.channel_fault(lib, ICS55, "short")
    lib.write_gds(tmp_path / "short.gds")
    fault = review.review(s, diagnostic_gds=tmp_path / "short.gds")
    assert fault["trace"]["issues"][0]["kind"] == "short"
    assert not fault["rc"] and fault["physical"] == fault["simulation"] == "unchecked"
    assert s.store.state()["best"] == child


def test_published_screen_and_electrical_confirmation():
    import csv
    import json
    from pathlib import Path

    docs = Path(__file__).resolve().parents[1] / "docs"

    def rows(path):
        with (docs / path).open() as stream:
            return list(csv.DictReader(stream))

    pairs = rows("agents/interfaces.csv")
    assert len(pairs) == len({(r["pdk"], r["topology"]) for r in pairs}) == 427
    original = {(r["pdk"], r["topology"]): r for r in rows("analog/layouts.csv")}
    modern = {r["topology"]: r for r in rows("icsprout55/extended/index.csv")}
    for r in pairs:
        if r["pdk"] == ICS55.name:
            assert r["design_id"] == modern[r["topology"]]["design_id"]
        else:
            previous = original.pop((r["pdk"], r["topology"]))
            assert all(r[k] == previous[k] for k in ("design_id", "short_gds_sha256", "refine_gds_sha256"))
    assert not original
    wins = [r for r in pairs if int(r["refine_wire_nm"]) < int(r["short_wire_nm"])]
    assert len(wins) == 329 and sum(not r["moved_ports"] for r in wins) == 58
    out = [r for r in wins if r["has_out"] == "True"]
    assert len(out) == 307 and sum("OUT" not in r["moved_ports"].split() for r in out) == 162

    plan = plans.read(docs / "agents/folded-plan.json")
    checks = json.loads((docs / "agents/folded-calibre.json").read_text())
    assert checks["blocks"]["folded_cascode"] == dict(gds_sha256=plan["gds_sha256"], violations={})
    measures = rows("agents/ics55-rc.csv")
    assert len(measures) == 12
    for r in measures:
        assert r["pre_functionality"] == r["post_functionality"] == "functional"
        assert r["design_id"] == modern[r["topology"]]["design_id"] and r["rc_corner"] == "TYP"
        assert int(r["wire_r"]) and int(r["wire_c"]) and len(r["dspf_sha256"]) == 64
        if r["attempt"] == "baseline":
            assert modern[r["topology"]]["gds_sha256"] == r["gds_sha256"]
        else:
            assert r["gds_sha256"] == plan["gds_sha256"]
    for corner in ("TT", "SS", "FF"):
        a, b, c = [r for r in measures if r["topology"] == "folded_cascode" and r["corner"] == corner]
        assert a["condition_id"] == b["condition_id"] == c["condition_id"]
        assert b["dspf_sha256"] != c["dspf_sha256"]
        assert all(b[k] == c[k] for k in b if k not in ("attempt", "dspf_sha256"))
        assert int(a["wire_nm"]) - int(c["wire_nm"]) == 3550
