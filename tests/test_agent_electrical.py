"""Electrical qualification and cohort identity, without external simulators."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from anakim_layout import circuit
from anakim_layout.agents import electrical
from benchmarks import agent_cohort


def test_cohort_strict_join_and_split():
    summary, cases = agent_cohort.cohort()
    assert summary == dict(archived=261, eligible=170, general=138, development=38, test=100,
                           topologies=63, pdks={"sky130": 38, "gf180mcu": 62}, lost=14, lost_corners=27)
    dev = {c["topology"] for c in cases if c["split"] == "development"}
    for case in cases:
        if case["split"] == "test":
            assert case["topology"] not in dev
        assert set(case["conditions"]) == {"TT", "FF", "SS"}
        assert len(set(case["conditions"].values())) == 3


def test_comparison_drift_detects_solver_identity_and_measurements():
    original = {"refined": "", "condition_id": "a", "pre_gain_db": "12", "post_gain_db": "2.3"}
    same = dict(condition_id="a", pre_gain_db=12., post_gain_db=2.3)
    assert not agent_cohort._drift(same, original)
    changed = dict(same, refined=True, condition_id="b", post_gain_db=2.31)
    assert set(agent_cohort._drift(changed, original)) == {"refined", "condition_id", "post_gain_db"}


def test_signed_margins_against_archived_classifications():
    c = agent_cohort
    cases = [case for case in c.cohort()[1] if case["split"] == "test"]
    history = c.DOCS / "postlayout"
    archive = {(c._key(row), row["corner"]): row for cat in {case["category"] for case in cases}
               for row in c._read(history / ("results.csv" if cat == "ota" else f"families/{cat}.csv"))}
    for case in cases:
        for corner in c.CORNERS:
            row = archive[c._key(case), corner]
            margin = min(c.margins(case["category"], row).values())
            assert (margin < 0) == (corner in case["lost"])


def test_paired_rebuilds_and_finer_step_confirmations():
    c = agent_cohort
    cases = {(case["pdk"], case["topology"]): case for case in c.cohort()[1] if case["split"] == "test"}
    rows = c._read(c.DOCS / "agents/cohort.csv")
    assert len(rows) == len(cases)
    changed = {}
    for row in rows:
        key = row["pdk"], row["topology"]
        case = cases.pop(key)
        assert row["design_id"] == case["design_id"] and row["compact_gds_sha256"] == case["gds_sha256"]
        assert row["drift"] == "False" and not row["incomparable"]
        assert row["compact_lost"].split() == case["lost"]
        for field in ("area_um2", "wire_nm", "margin"):
            delta = float(row["short_" + field]) - float(row["compact_" + field])
            assert float(row["delta_" + field]) == pytest.approx(delta)
        if row["compact_lost"] != row["short_lost"]:
            for method in ("compact", "short"):
                for corner in c.CORNERS:
                    changed[key, method, corner] = (case["conditions"][corner], row[method + "_gds_sha256"],
                                                    corner in row[method + "_lost"].split())
    assert len(changed) == 24
    assert sum(r["outcome"] == "recovered" for r in rows) == 2
    assert sum(r["outcome"] == "retained" for r in rows) == 86
    for r in c._read(c.DOCS / "agents/refined.csv"):
        key = r["pdk"], r["topology"]
        assert changed.pop((key, r["method"], r["corner"])) == (
            r["condition_id"], r["gds_sha256"], r["lost_function"] == "True")
        assert r["stable"] == "True" and float(r["max_step_s"]) > 0
    assert not changed


def _report():
    common = dict(reproduced=True, pre_functionality="functional", post_functionality="functional")
    return dict(corners=["TT", "SS"], errors=[], margins={}, worst={}, worst_corners={},
                extraction=dict(cap_ff={"OUT": 11.2}),
                measurements=dict(TT=dict(common, post_tone1_v=.006, post_tone2_v=.005, post_max_error_v=.1),
                                  SS=dict(common, post_tone1_v=.00045, post_tone2_v=.006, post_max_error_v=.2)))


def test_two_tones_maximum_error_and_signed_margins():
    r = _report()
    electrical._qualify(r, {"weakest_tone_v": {"min": .0005}, "max_error_v": {"max": .15}})
    assert r["status"] == "failed"
    assert r["worst"]["weakest_tone_v"] == .00045
    assert r["worst_corners"]["max_error_v"] == "SS"
    assert r["worst"]["out_parasitic_ff"] == 11.2
    assert r["margins"]["TT"]["max_error_v"] == pytest.approx(.05)
    assert r["margins"]["SS"]["weakest_tone_v"] == pytest.approx(-.00005)
    assert len(r["errors"]) == 2
    r = _report()
    electrical._qualify(r, {"max_error_v": {"max": .2}})
    assert r["status"] == "pass"


@pytest.mark.parametrize("invalid", [dict(pre_functionality="nonfunctional"), dict(reproduced=False),
                                     dict(post_functionality="nonfunctional")])
def test_measured_limit_cannot_compensate_failed_replay(invalid):
    r = _report()
    r["measurements"]["SS"].update(invalid)
    electrical._qualify(r, {"max_error_v": {"max": .7}})
    assert r["status"] == "failed" and r["errors"][0]["corner"] == "SS"


def test_missing_metric_and_missing_corner_never_qualify():
    r = _report()
    with pytest.raises(ValueError, match="missing finite metric"):
        electrical._qualify(r, {"gain_db": {"min": 5}})
    r["measurements"].pop("TT")
    with pytest.raises(ValueError, match="missing electrical corners"):
        electrical._qualify(r, {})


def test_missing_reports_and_unsupported_process(tmp_path):
    r = electrical.evaluate(tmp_path, tmp_path / "attempt", corners=["TT"])
    assert r["status"] == "inconclusive" and "result.json" in r["errors"][0]["message"]
    assert not electrical.fingerprint({"pdk": "asap7"}, ["TT"])["supported"]
    with pytest.raises(ValueError, match="distinct"):
        electrical.environment("sky130", tmp_path, ["TT", "TT"])
    # A failed attempt must never overwrite its own evidence or another job.
    other = electrical.evaluate(tmp_path, tmp_path / "attempt", corners=["TT"])
    assert other["errors"][0]["rule"] == "destination"
    assert json.loads((tmp_path / "attempt/electrical.json").read_text()) == r


def test_conditions_cache_invalidates_on_release_change(tmp_path, monkeypatch):
    monkeypatch.setattr(circuit, "ANAKIM", tmp_path)
    table = tmp_path / "data/releases/phase1/ota.csv.gz"
    table.parent.mkdir(parents=True)
    monkeypatch.setattr(electrical.postlayout, "conditions",
                        lambda group, corners: {("a", "TT"): table.read_text()})
    design = dict(phase="phase1", category="ota", design_id="a")
    for value in ("original", "changed"):
        table.write_text(value)
        assert electrical._rows(design, ["TT"])["TT"] == value


def test_verified_rc_summary_excludes_devices_and_attributes_coupling(tmp_path):
    c = SimpleNamespace(pdk="sky130", topology="tg_mux", ports=["OUT", "IP", "VSS"])
    directory = tmp_path / c.pdk / c.topology / "pex_lumped"
    directory.mkdir(parents=True)
    (directory / "flat.ext").write_text('scale 1000 1 500000\nnode "OUT" 1 1000\nnode "IP" 1 250\n'
                                        'cap "OUT" "IP" 30\nsubstrate "VSS" 1 0\n')
    post = "R1 IP IP.n0 1\nRstrip2 IP OUT 100\nC3 IP.n0 OUT 0.03f\nCunit4 IP OUT 1e-12\n"
    stats = dict(magic_nets=3, distributed_nets=1, lumped_nets="VSS", wire_r=1, wire_c=1)
    r = electrical._network(tmp_path, (c, "", post, {"IP": "IP.n0", "OUT": "OUT"}, stats))
    assert r["cap_ff"] == {"IP": .28, "OUT": 1.03}
    assert r["wire_segments"] == {"IP": 1} and r["lumped_nets"] == ["VSS"]
    assert not Path(r["graph"]).is_absolute()
    graph = json.loads((tmp_path / r["graph"]).read_text())
    assert graph["coupling_ff"] == [["IP", "OUT", .03]]
    assert graph["resistors_ohm"] == [["IP", "IP.n0", 1]]
