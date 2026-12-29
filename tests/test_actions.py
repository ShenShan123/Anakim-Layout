"""Edits must operate on trusted groups, then survive emission and readback."""

from copy import deepcopy
import json

import pytest

from anakim_layout import actions, circuit, layout, placement, plans
from anakim_layout.tech import SKY130, GF180, TECHS
from anakim_layout.verification import parameters


def _case(name, tech=SKY130, **sizes):
    params = next(parameters.combinations(name, tech.name))
    c = circuit.load(name, tech.name, {**params, **sizes})
    spec = plans.recipe(c, placement.select_plan(c, tech))
    return c, spec


def _verify(c, tech, spec, tmp_path):
    selected = plans.realize(c, tech, json.loads(json.dumps(spec)))
    assert plans.recipe(c, selected) == spec
    path = tmp_path / f"{c.topology}.gds"
    geometry = layout.emit_gds(c, tech, path, selected)
    parameters.check_readback(c, tech, path, geometry)
    actions.check_requirements(c, tech, spec, geometry)
    return geometry


def test_reject_out_of_bounds_and_untrusted_fields():
    c, spec = _case("tg_mux")
    for action in (
        None, [], {}, {"action": "set_mim_bottom", "net": "OUT"},
        {"action": "shift_upper", "slots": 1, "passed": True},
        {"action": "shift_upper", "slots": 0.0},
        {"action": "shift_upper", "slots": -actions.MAX_SHIFT - 1},
        {"action": "widen_trunk", "net": "VSS", "multiple": 1},
        {"action": "widen_trunk", "net": "A", "multiple": True},
        {"action": "widen_trunk", "net": "OUT", "multiple": 5},
        {"action": "set_port_side", "net": "SA", "side": "west"},
        {"action": "set_port_side", "net": "OUT", "side": "north"},
        {"action": "swap_groups", "groups": ["stale", "other"]},
        {"action": "swap_groups", "groups": [spec["lower"][0]["id"], spec["upper"][0]["id"]]},
        {"action": "swap_groups", "groups": ["a"]},
        {"action": "swap_stages", "stages": ["a", "b"]},
    ):
        with pytest.raises(actions.ActionError):
            actions.apply(c, SKY130, spec, action)
    assert actions.apply(c, SKY130, spec, dict(action="shift_upper", slots=0)) == spec
    assert actions.apply(c, SKY130, spec, dict(action="widen_trunk", net="VSS", multiple=2)) == spec


def test_menu_and_independent_siblings(tmp_path):
    c, parent = _case("tg_mux", cpf=.05, rlk=640, rsk=3.2, width=1800)
    saved = deepcopy(parent)
    menu = actions.menu(c, SKY130, parent)
    by_type = {option["action"]: option for option in menu}
    assert set(by_type) == {"swap_groups", "set_mim_bottom", "widen_trunk", "shift_upper",
                            "set_bank", "set_passive_variant", "set_port_side"}
    for request in by_type.values():
        child = actions.apply(c, SKY130, parent, request)
        assert child != parent
        _verify(c, SKY130, child, tmp_path)
        child["lower"][0]["members"].clear()
        assert parent == saved
    plate = by_type["set_mim_bottom"]
    with pytest.raises(actions.ActionError) as error:
        actions.apply(c, SKY130, parent, dict(plate, net="VDD"))
    assert set(error.value.details["expected"]) == {"OUT", "VSS"}
    with pytest.raises(actions.ActionError, match="target"):
        actions.apply(c, SKY130, parent, dict(plate, group="CO"))


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_complete_matches_and_pins(tech, tmp_path):
    c, parent = _case("ota_5t", tech, inp=12 if tech.fin_pitch else 3000, minp=8)
    child = actions.apply(c, tech, parent, dict(action="set_port_side", net="IP", side="east"))
    child = actions.apply(c, tech, child, dict(action="widen_trunk", net="IP", multiple=3))
    assert child["trunk_multipliers"] == {"IP": 3, "IM": 3}
    result = _verify(c, tech, child, tmp_path)
    assert any(pair.get("pattern") == "ABBA" for pair in result["symmetry_pairs"])
    for field in ("symmetry_pairs", "ports_nm", "instances"):
        bad = deepcopy(result)
        bad[field].clear()
        with pytest.raises(ValueError, match=field):
            actions.check_requirements(c, tech, child, bad)
    bad = deepcopy(child)
    for group in bad["lower"] + bad["upper"]:
        group["pairs"].clear()
    with pytest.raises(ValueError):
        actions.check_requirements(c, tech, bad, dict(result, symmetry_pairs=[]))
    with pytest.raises(ValueError, match="port side"):
        plans.realize(c, tech, dict(child, port_sides={"UNKNOWN": "west"}))


def test_matched_and_split_passives(tmp_path):
    c, parent = _case("n_latch", width=1100, rlk=80, rtk=16, cff=64)
    menu = actions.menu(c, SKY130, parent)
    request, = [a for a in menu if a["action"] == "set_mim_bottom"]
    child = actions.apply(c, SKY130, parent, request)
    assert {tuple(sorted(p["mim_bottom"].items())) for p in (parent, child)} == {
        (("CM", "VDD"), ("CP", "VDD")), (("CM", "OM"), ("CP", "OP"))}
    _verify(c, SKY130, child, tmp_path)
    c, parent = _case("flying_cap_2to1", GF180, width=600, flypf=40, outpf=160)
    groups = [g for g in parent["lower"] + parent["upper"] if g["members"] == ["CO"]]
    assert len(groups) > 1
    request = dict(action="set_mim_bottom", group=groups[-1]["id"], net="VSS")
    child = actions.apply(c, GF180, parent, request)
    assert child == actions.apply(c, GF180, parent, dict(request, group=groups[0]["id"]))
    _verify(c, GF180, child, tmp_path)
    for action in actions.menu(c, GF180, parent):
        if action["action"] == "swap_groups":
            # A crossing of two split occurrences would silently change their IDs.
            plans.realize(c, GF180, actions.apply(c, GF180, parent, action))


def test_matched_pa_trunks(tmp_path):
    c, parent = _case("ai_pa", width=2300, mir=3000)
    child = actions.apply(c, SKY130, parent, dict(action="widen_trunk", net="PNET7", multiple=4))
    assert child["trunk_multipliers"] == {"PNET7": 4, "PNET8": 4}
    _verify(c, SKY130, child, tmp_path)
    with pytest.raises(actions.ActionError):
        actions.apply(c, SKY130, child, dict(action="widen_trunk", net="PNET8", multiple=3))
    broken = dict(child, trunk_multipliers={"PNET7": 4})
    plan = plans.realize(c, SKY130, broken)
    geometry = layout.emit_gds(c, SKY130, tmp_path / "broken.gds", plan)
    with pytest.raises(ValueError, match="matched trunk"):
        actions.check_requirements(c, SKY130, broken, geometry)


@pytest.mark.parametrize("name, tech", [
    ("flash_preamp_4b", GF180),
    ("string_tree_4b", TECHS["freepdk45"]),
    ("sys_gainbank_open_8", TECHS["asap7"]),
    ("linear_deg_9", SKY130),
    ("shunt_gated_11", GF180),
    ("sys_currentdac_gate_8", TECHS["freepdk45"]),
    ("sys_powergate_stack_8", TECHS["asap7"]),
    ("sys_sensorhub_guard_8", SKY130),
])
def test_array_moves_keep_stages_intact(name, tech, tmp_path):
    c, parent = _case(name, tech)
    menu = actions.menu(c, tech, parent)
    assert {a["action"] for a in menu} == {"swap_stages", "set_port_side"}
    with pytest.raises(actions.ActionError, match="unsupported"):
        actions.apply(c, tech, parent, dict(action="shift_upper", slots=1))
    request = next(a for a in menu if a["action"] == "swap_stages")
    child = actions.apply(c, tech, parent, request)
    assert child["stage_order"][:2] == request["stages"][::-1]
    _verify(c, tech, child, tmp_path)
    assert actions.apply(c, tech, child, request) == parent
    broken = deepcopy(child)
    broken["lower"].reverse()
    with pytest.raises(ValueError, match="array"):
        plans.realize(c, tech, broken)
    with pytest.raises(ValueError, match="stage"):
        plans.realize(c, tech, dict(child, stage_order=["unknown"]))
