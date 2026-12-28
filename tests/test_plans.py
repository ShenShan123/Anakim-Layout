"""Replay routed decisions independently of the searches that selected them."""

from copy import deepcopy
import csv
from hashlib import sha256
import json
from pathlib import Path
import sys

import gdstk
import pytest

from anakim_layout import build, circuit, cli, layout, placement, plans, views
from anakim_layout.tech import GF180, SKY130, TECHS
from anakim_layout.verification import klayout, parameters


DOCS = Path(__file__).resolve().parents[1] / "docs"


def no_search(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("replay ran a floorplan search")

    for name in ("select_plan", "_search", "_shorten", "_characterized", "_array_plan"):
        monkeypatch.setattr(placement, name, unexpected)


@pytest.fixture(scope="module")
def mux():
    with (DOCS / "agents/mux.csv").open() as stream:
        cases = {r["candidate"]: r for r in csv.DictReader(stream)}
    design, = build.select("mux", {"tg_mux"}, {"sky130"}, cases["compact"]["design_id"])
    return design, cases


def test_pilot_branches_replay_and_locate_cuts(mux, tmp_path, monkeypatch):
    design, cases = mux
    saved, original = {}, {}
    for label in ("compact", "short", "plus", "minus", "plate"):
        spec = None
        if label == "plus":
            no_search(monkeypatch)
        if label not in ("compact", "short"):
            spec = deepcopy(saved["short"]["placement"])
            spec["offset_nm"] += {"plus": 1, "minus": -1, "plate": 0}[label] * SKY130.slot
            if label == "plate":
                spec["mim_bottom"]["CO"] = "VSS"
        block = build._generate(design, tmp_path / label, True, label != "compact", recipe=spec)
        original[label] = block.gds
        path = block.gds.with_name("plan.json")
        saved[label] = plans.read(path)
        assert sha256(path.read_bytes()).hexdigest() == block.record["plan_sha256"]
        assert block.record["gds_sha256"] == cases[label]["gds_sha256"]
        assert block.record["routing_length_nm"] == int(cases[label]["routing_length_nm"])
        assert block.record["mim_bottom"]["CO"] == cases[label]["co_bottom"]

    assert [g["members"][0] for g in saved["short"]["placement"]["upper"]][-2:] == ["RB", "RA"]

    def groups(r):
        return {g["id"] for side in ("lower", "upper") for g in r["placement"][side]}

    for label, record in saved.items():
        assert groups(record) == groups(saved["compact"])
        replay = build._generate(design, tmp_path / "replayed" / label, True, label != "compact", replay=record)
        assert replay.gds.read_bytes() == original[label].read_bytes()
        assert plans.read(replay.gds.with_name("plan.json")) == record
        options = dict(candidate=label, viewport_nm=[29700, -820, 32700, 1280],
                       layers=["met2", "via2", "met3"], width_px=600)
        view = views.render(replay.gds, SKY130, **options)
        assert view.svg == views.render(replay.gds, SKY130, **options).svg
        assert view.metadata["gds_sha256"] == cases[label]["gds_sha256"]
        top, = gdstk.read_gds(replay.gds, unit=1e-9).top_level()
        cuts = {(round(x), round(y)) for poly in top.polygons
                if (poly.layer, poly.datatype) == SKY130.layers["via2"]
                for x, y in [poly.points.mean(axis=0)] if 29700 <= x <= 32700 and -820 <= y <= 1280}
        expected = {(30800, 890), (31600, 305)} if label == "plate" else {(30800, 305), (31600, 890)}
        assert cuts == expected
        for x in (30800, 31600):
            for y in (305, 890):
                hits = view.at_pixel((x - 29700) / 5, (1280 - y) / 5)
                assert sum(hit["layer"] == "via2" for hit in hits) == int((x, y) in cuts)


@pytest.mark.parametrize("name, tech, short", [
    ("ota_5t", SKY130, False), ("ai_pa", SKY130, True), ("sky_at_1197", SKY130, True),
    ("flash_preamp_4b", GF180, False), ("sys_gainbank_open_8", TECHS["asap7"], True),
    ("string_tree_4b", TECHS["freepdk45"], False),
])
def test_replay_special_plans_without_search(name, tech, short, tmp_path, monkeypatch):
    if name in ("ai_pa", "sky_at_1197"):
        sizes = placement._floorplan_constraints()[tech.name][name]["sizes"]
    else:
        sizes = next(parameters.combinations(name, tech.name))
    if name == "ota_5t":
        sizes.update(inp=3000, minp=8)
    c = circuit.load(name, tech.name, sizes)
    original = placement.select_plan(c, tech, short_wires=short)
    spec = json.loads(json.dumps(plans.recipe(c, original), sort_keys=True))
    no_search(monkeypatch)
    replay = plans.realize(c, tech, spec)
    assert original == replay
    if name == "ai_pa":
        assert replay.trunk_multipliers["PNET7"] == 4
    elif name == "ota_5t":
        assert any(pair.common_centroid for row in replay.rows for pair, _ in row.pairs)
    elif original.array:
        spec["upper"].reverse()
        with pytest.raises(ValueError, match="array"):
            plans.realize(c, tech, spec)
    for label, selected in [("original", original), ("replay", replay)]:
        path = tmp_path / f"{label}.gds"
        geometry = layout.emit_gds(c, tech, path, selected)
        parameters.check_readback(c, tech, path, geometry)
    assert (tmp_path / "original.gds").read_bytes() == (tmp_path / "replay.gds").read_bytes()


def test_split_occurrences_and_independent_plate_bindings():
    c = circuit.load("flying_cap_2to1", GF180.name, dict(width=600, flypf=40, outpf=160))
    original = placement.select_plan(c, GF180)
    spec = plans.recipe(c, original)
    parts = [g for g in spec["lower"] + spec["upper"] if g["members"] == ["CO"]]
    assert len({g["id"] for g in parts}) == len(parts) > 1
    assert [g["occurrence"] for g in parts] == list(range(len(parts)))
    assert plans.realize(c, GF180, spec) == original
    spec["mim_bottom"]["CO"] = "VSS"
    moved = plans.realize(c, GF180, spec)
    assert all(b.mim_bottom["CO"] == "VSS" for b in moved.lower + moved.upper if "CO" in b.mim_bottom)
    assert plans.recipe(c, original)["mim_bottom"]["CO"] == "OUT"
    parts[-1]["id"] = parts[0]["id"]
    with pytest.raises(ValueError, match="duplicate"):
        plans.realize(c, GF180, spec)


def test_matched_capacitors_must_move_together():
    c = circuit.load("n_latch", SKY130.name, dict(width=1100, rlk=80, rtk=16, cff=64))
    spec = plans.recipe(c, placement.select_plan(c, SKY130, short_wires=True))
    assert spec["mim_bottom"] == {"CP": "VDD", "CM": "VDD"}
    spec["mim_bottom"]["CP"] = "OP"
    with pytest.raises(ValueError, match="MIM binding"):
        plans.realize(c, SKY130, spec)
    spec["mim_bottom"]["CM"] = "OM"
    assert plans.recipe(c, plans.realize(c, SKY130, spec)) == spec


def test_reject_stale_or_corrupt_records(mux, tmp_path, monkeypatch):
    design, _ = mux
    original = build._generate(design, tmp_path / "source", True, False)
    record = plans.read(original.gds.with_name("plan.json"))
    no_search(monkeypatch)
    for path, value in [
        (("version",), True), (("version",), 2), (("passed",), True),
        (("inputs", "source_sha256"), "a" * 64), (("inputs", "sizes", "width"), 900),
        (("inputs", "design_id"), "b" * 64), (("inputs", "common_centroid"), False),
        (("placement", "offset_nm"), 1), (("placement", "offset_nm"), 2000.0),
        (("placement", "upper", 0, "pairs"), []), (("placement", "upper", 0, "members"), []),
        (("placement", "lower", 0, "cells"), ["unknown"]), (("placement", "lower", 0, "id"), "stale"),
        (("placement", "mim_bottom", "CO"), "VDD"), (("placement", "trunk_multipliers"), {"VSS": 1}),
        (("placement", "trunk_multipliers"), {"OUT": True}), (("placement", "offset_nm"), SKY130.pitch + 2**32 * SKY130.slot),
        (("routing", "ports_nm", "A", 0), 0), (("routing", "trunks_nm", "OUT", 3), 1),
        (("routing", "pins_nm", "OUT"), []), (("gds_sha256",), "0" * 64),
    ]:
        bad = deepcopy(record)
        field = bad
        for key in path[:-1]:
            field = field[key]
        field[path[-1]] = value
        with pytest.raises(ValueError):
            build._generate(design, tmp_path / "bad", True, False, replay=bad)
    assert not list((tmp_path / "bad").rglob("plan.json"))
    assert not list((tmp_path / "bad").rglob("result.json"))


@pytest.mark.skipif(not klayout.available(), reason="requires KLayout")
def test_cli_exact_replay(mux, tmp_path, monkeypatch):
    design, _ = mux
    source = build._generate(design, tmp_path / "parent", False, True)
    out = tmp_path / "child"
    args = ["anakim-layout", "--replay", str(source.gds.with_name("plan.json")), "--jobs", "1", "--out", str(out)]
    monkeypatch.setattr(sys, "argv", args)
    assert cli.main() == 0
    summary = json.loads((out / "summary.json").read_text())
    assert summary["clean"] and summary["replay"]["gds_sha256"] == source.record["gds_sha256"]
    with (out / "index.csv").open() as stream:
        row, = csv.DictReader(stream)
    result = json.loads((out / row["report"]).read_text())
    assert result["passed"] and result["drc"]["clean"] and result["lvs"]["clean"]
    assert result["plan_sha256"] == source.record["plan_sha256"]
    assert (out / row["gds"]).read_bytes() == source.gds.read_bytes()
    saved = plans.read(source.gds.with_name("plan.json"))
    rebuilt = build.build(design, tmp_path / "library", replay=saved)
    assert rebuilt["passed"] and rebuilt["gds_sha256"] == source.record["gds_sha256"]
    with pytest.raises(SystemExit):
        cli.main()  # Protect the previous evidence.
    monkeypatch.setattr(sys, "argv", [*args[:-1], str(tmp_path / "changed"), "--short-wires"])
    with pytest.raises(SystemExit):
        cli.main()
