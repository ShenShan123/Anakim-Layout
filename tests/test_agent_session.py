"""Exercise the real JSON boundary, persistence and independent promotion checks."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import shutil

import pytest

from anakim_layout.agents import Session, policy, search
from anakim_layout.agents.store import read, write
from anakim_layout.verification import klayout


def test_protocol_rejects_untrusted_payloads(tmp_path):
    s = Session(tmp_path / "unused")
    for request in [None, [], {"op": []}, {}, {"op": "exec"}, {"op": "start", "version": True},
                    {"op": "start", "out": "/tmp"}, {"op": "start", "passed": True},
                    {"op": "start", "topology": "../../dut", "pdk": "sky130"},
                    {"op": "start", "legacy": "x"}, {"op": "run", "job": "../work"}]:
        assert s.request(request)["status"] == "rejected"
    assert not s.root.exists()
    for request in [dict(budget=dict(media=-1)), dict(budget=dict(physical=True)),
                    dict(budget=dict(seconds=0)), dict(constraints=dict(rotate=False)),
                    dict(constraints=dict(port_sides=dict(A="north"))), dict(objective=[]),
                    dict(objective=[dict(metric="a", goal="bad")]), dict(electrical=False, corners=["SS"]),
                    dict(electrical=False, limits={"x": {"max": 1}}), dict(corners=["TT", "TT"]),
                    dict(limits={"x": {"min": 1, "max": 2}})]:
        with pytest.raises(ValueError):
            policy.parse(request)


def test_policy_prefers_only_functional_comparable_measurements():
    settings = policy.parse(dict(corners=["TT", "SS"], objective=[dict(metric="gain", goal="max", tolerance=.1),
                                                                 dict(metric="area_um2")]))
    inputs = dict(supported=True, condition_ids={"TT": "a", "SS": "b"})
    settings.update(pins=dict(electrical=inputs), design=dict(design_id="id"))
    rows = {k: dict(condition_id=v, post_gain=g, reproduced=True, pre_functionality="functional",
                    post_functionality="functional") for (k, v), g in zip(inputs["condition_ids"].items(), (17, 14))}
    c = dict(metrics=dict(area_um2=7), physical=dict(status="pass"), gds_sha256="hash", violations=[],
             simulation=dict(status="pass", stage="simulation", measurements=rows, inputs=inputs,
                             gds_sha256="hash", design_id="id", extraction=dict(lumped_nets=[])))
    assert policy.qualified(c, settings) and policy.scores(c, settings)["gain"] == 14
    lumped = deepcopy(c)
    lumped["simulation"]["extraction"]["lumped_nets"] = ["VSS"]
    assert not policy.qualified(lumped, settings)
    assert not policy.comparable(c, lumped, settings)
    approximation = policy.parse(dict(corners=["TT", "SS"], constraints=dict(allow_lumped=True)))
    assert policy.qualified(lumped, settings | {"constraints": approximation["constraints"]})
    trial = deepcopy(c)
    ss = trial["simulation"]["measurements"]["SS"]
    ss["post_gain"] = 13.99
    trial["metrics"]["area_um2"] = 6
    assert policy.compare(trial, c, settings) == -1
    ss["post_gain"] = 13
    assert policy.compare(trial, c, settings) == 1
    ss["refined"] = True
    assert not policy.comparable(c, trial, settings)
    for key, value in [("pre_functionality", "nonfunctional"), ("post_functionality", "nonfunctional"),
                       ("reproduced", False), ("condition_id", "other")]:
        broken = deepcopy(c)
        broken["simulation"]["measurements"]["SS"][key] = value
        assert not policy.qualified(broken, settings)
    trial["simulation"]["measurements"].pop("TT")
    assert not policy.qualified(trial, settings)


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    if not klayout.available():
        pytest.skip("requires KLayout")
    s = Session(tmp_path_factory.mktemp("session"))
    r = s.request(dict(op="start", topology="tg_mux", pdk="sky130", budget=dict(media=6)))
    assert r["status"] == "pass", r
    assert r["best"] == r["baselines"]["short"]
    assert r["fallback"] == r["baselines"]["compact"]
    assert r["attachments"][0]["data"].startswith("<svg")
    assert len(r["graph"]["ports"]) > 2 and r["record"]["physical"]["drc"]["rules"] == 381
    return s


@pytest.fixture
def session(base, tmp_path):
    return Session(shutil.copytree(base.root, tmp_path / "experiment"))


def shift(n):
    return dict(action="shift_upper", slots=n)


def test_resume_proposal_ambiguity_stale_view_and_budget(session):
    s = session
    short = s.inspect()["baselines"]["short"]
    crop = dict(op="inspect", candidate=short, layers=["met2", "via2", "met3"],
                viewport_nm=[29700, -820, 32700, 1280], width_px=600)
    r = s.request(crop)
    assert r["attachments"] == s.request(crop)["attachments"] and r["remaining"]["media"] == 4
    view = r["attachments"][0]["id"]
    pixel = dict(op="inspect", candidate=short, view=view, pixel=[220, 195], views=[])
    selection = s.request(pixel)
    assert {h["layer"] for h in selection["hits"]} == {"met2", "met3", "via2"}
    assert all(h["net"] == "OUT" for h in selection["hits"])
    plate = next(a for a in selection["actions"] if a["action"] == "set_mim_bottom")
    trials = [plate, dict(plate, net="VDD"), dict(action="shift_upper", range=[-1, 1]),
              dict(shift(1), passed=True)]
    p = s.request(dict(op="propose", parent=short, trials=trials, view=view, hypothesis="reduce OUT loading"))
    a, bad, left, zero, right, extra = p["trials"]
    assert bad["status"] == extra["status"] == "rejected" and set(bad["expected"]) == {"OUT", "VSS"}
    assert zero["status"] == "unchanged"
    assert left["metrics"] == a["metrics"] and left["candidate"] != a["candidate"]
    assert p["remaining"]["trials"] == 125
    assert s.request(dict(pixel, candidate=a["candidate"]))["status"] == "rejected"
    s = Session(s.root)
    again = s.request(dict(op="propose", parent=short, trials=[plate]))
    assert again["status"] == "unchanged" and again["remaining"]["trials"] == 125
    r = s.request(dict(op="compare", parent=short, candidate=a["candidate"], branch=True,
                       layers=crop["layers"], viewport_nm=crop["viewport_nm"]))
    assert len(r["attachments"]) == 4 and r["remaining"]["media"] == 0
    assert s.request(crop)["status"] == "ok"  # existing cache is free
    assert s.request(dict(crop, candidate=right["candidate"]))["status"] == "rejected"
    assert any(e.get("hypothesis") == "reduce OUT loading" for e in s.inspect(history=True)["history"])


def test_deferred_checks_cancellation_and_best(session):
    s = session
    initial = s.store.state()["best"]
    child = s.propose(initial, [shift(1)])["trials"][0]["candidate"]
    promotion = dict(op="promote", candidate=child, incumbent=initial)
    assert s.request(promotion)["status"] == "rejected"
    j = s.evaluate(child, defer=True)
    assert Session(s.root).inspect(job=j["job"])["status"] == "queued"
    assert s.request(dict(op="evaluate", candidate=child, defer=True))["status"] == "rejected"
    assert s.cancel(j["job"])["status"] == "cancelled"
    assert s.run(j["job"])["status"] == "cancelled"
    assert s.store.state()["used"]["physical"] == 1
    new = s.evaluate(child, defer=True)
    result = Session(s.root).run(new["job"])
    assert result["status"] == "pass" and s.store.state()["best"] == initial
    assert s.evaluate(child)["cached"]
    assert s.request(dict(promotion, incumbent=None))["status"] == "rejected"
    confirmed = s.request(promotion)
    assert confirmed["promoted"] and confirmed["best"] == child and confirmed["remaining"]["confirmations"] == 0
    assert result["record"]["physical"]["directory"] != confirmed["record"]["physical"]["directory"]
    assert s.inspect(initial, views=[])["record"]["physical"]["status"] == "pass"


def test_concurrent_siblings_and_missing_evidence(session):
    s = session
    baseline = s.store.state()["best"]
    with ThreadPoolExecutor(3) as pool:
        proposals = list(pool.map(lambda n: Session(s.root).propose(baseline, [shift(n)])["trials"][0], [1, -1, 1]))
    children = {r["candidate"] for r in proposals}
    assert len(children) == 2 and sum(r["status"] == "routed" for r in proposals) == 2
    reservations = [s.evaluate(k, defer=True)["job"] for k in children]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(s.run, reservations))
    assert all(r["status"] == "pass" for r in results)
    assert len({r["record"]["physical"]["directory"] for r in results}) == 2
    best = min((r["record"] for r in results), key=lambda c: c["metrics"]["routing_length_nm"])
    (s.root / best["physical"]["directory"] / "drc.lyrdb").unlink()
    r = s.request(dict(op="promote", candidate=best["id"], incumbent=baseline))
    assert r["status"] == "inconclusive" and r["best"] == baseline and "drc.lyrdb" in r["error"]
    assert s.request(dict(op="evaluate", candidate=best["id"]))["status"] == "inconclusive"


def test_reject_corruption_and_foreign_inputs(session, monkeypatch):
    s = session
    key = s.store.state()["best"]
    assert s.request(dict(op="start", topology="tg_mux", pdk="sky130"))["status"] == "rejected"
    assert s.request(dict(op="inspect", candidate="../outside"))["status"] == "rejected"
    from anakim_layout.agents import evidence
    with monkeypatch.context() as m:
        m.setattr(evidence, "pins", lambda *args: {"binary_sha256": "other"})
        r = s.request(dict(op="evaluate", candidate=key))
        assert r["status"] == "inconclusive" and "changed" in r["error"]
    c = s.store.state()["candidates"][key]
    gds = evidence.load(s.root, s.manifest, c)[2]
    gds.write_bytes(b"stale")
    assert s.request(dict(op="inspect", candidate=key))["status"] == "inconclusive"
    write(s.store.manifest, dict(s.manifest, budget={}))
    assert s.request(dict(op="inspect"))["status"] == "inconclusive"


def test_campaign_determinism_and_untrusted_guide(session):
    s = session
    initial = s.store.state()["best"]
    menu = s.inspect(initial, views=[])["actions"]
    assert search.order(menu, "random", 19, None) == search.order(menu, "random", 19, None)
    assert search.order(menu, "random", 19, None) != search.order(menu, "random", 73, None)
    guide = dict(hypothesis="shorten the channel", actions=[shift(1)])
    assert search.order(menu, "guided", 0, guide)[0] == shift(1)
    assert s.request(dict(op="search", method="guided", guide=dict(guide, actions=[shift(42)])))["status"] == "rejected"
    r = s.request(dict(op="search", trials=4, checks=1, promote=False))
    assert r["status"] == "ok" and r["costs"]["physical"] == 1 and r["best"] == initial
    assert r["finalist"] != initial and r["frontiers"]["physical"]
    assert r["stop"] == "budget"


def test_compare_and_swap_rechecks_late_confirmation(session):
    s = session
    baseline = s.store.state()["best"]
    child = s.propose(baseline, [shift(1)])["trials"][0]["candidate"]
    assert s.evaluate(child)["status"] == "pass"
    job = s.promote(child, incumbent=baseline, defer=True)
    # Another worker committed a new incumbent after this reservation.
    with s.store.transaction(dict(op="test")) as state:
        state["best"] = state["baselines"]["compact"]
    r = s.run(job["job"])
    assert r["status"] == "inconclusive" and "incumbent changed" in r["error"]
    assert s.store.state()["best"] == s.store.state()["baselines"]["compact"]
    assert not s.store.state()["candidates"][child].get("confirmation")


def test_expiry_and_cache_budget(session, monkeypatch):
    from anakim_layout.agents import store
    s = session
    parent = s.store.state()["best"]
    request = dict(op="inspect", candidate=parent, views=["crop"], layers=["met2", "via2", "met3"])
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(s.request, [request, request])
    assert a["attachments"] == b["attachments"]
    assert s.store.state()["used"]["media"] == 2
    assert s.request(dict(op="evaluate", candidate=parent, stage=""))["status"] == "rejected"
    end = s.manifest["deadline"]
    monkeypatch.setattr(store.time, "time", lambda: end + 1)
    assert s.request(request)["remaining"]["seconds"] == 0
    trial = s.propose(parent, [shift(1)])["trials"][0]
    assert trial["status"] == "inconclusive" and "wall time" in trial["error"]


def test_no_electrical_credit_for_unsupported_process(tmp_path):
    if not klayout.available():
        pytest.skip("requires KLayout")
    s = Session(tmp_path / "unsupported")
    r = s.request(dict(op="start", topology="flash_preamp_4b", pdk="asap7", views=[],
                       constraints=dict(array_edits=False, port_sides={"OUT": "west"}), electrical=True))
    assert r["status"] == "inconclusive" and r["best"] is None
    assert r["fallback"] and r["actions"] == []
    assert r["record"]["physical"]["status"] == "pass"
    assert r["record"]["simulation"]["status"] == "inconclusive"
    assert s.request(dict(op="promote", candidate=r["fallback"], incumbent=None))["status"] == "rejected"
    assert s.request(dict(op="propose", parent=r["fallback"], trials=[shift(1)]))["status"] == "rejected"


def test_legacy_masks_with_unmatched_bytes_remain_read_only(base, tmp_path):
    import gdstk
    from anakim_layout.agents.store import file_hash
    path = tmp_path / "tg_mux.gds"
    state = base.store.state()
    directory = base.root / state["candidates"][state["best"]]["physical"]["directory"]
    gdstk.read_gds(directory / path.name).write_gds(path)
    record = read(directory / "result.json")
    record["gds_sha256"] = file_hash(path)
    old = path.with_name("result.json")
    old.write_text(json.dumps(record))
    s = Session(tmp_path / "migrate")
    result = s.start("tg_mux", "sky130", design_id=base.design.design_id, legacy=old, views=[])
    assert result["legacy"]["read_only"]
    assert s.inspect("legacy")["status"] == "read_only"
    assert s.request(dict(op="propose", parent="legacy", trials=[shift(1)]))["status"] == "rejected"
