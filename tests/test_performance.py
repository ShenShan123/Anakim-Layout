"""Performance acceptance must be independent of a clean physical report."""

from types import SimpleNamespace

import pytest

from anakim_layout import build, circuit
from anakim_layout.tech import TECHS

pytest.importorskip("pandas")
from anakim_layout.verification import channel_rc, performance


def bandgap(corner, temp):
    return dict(corner=corner, temperature_c=temp, vdd_v=2., functionality="functional", ref_v=1.,
                ref_span_v=.2 if corner == "TT" else None, late_span_v=0., line_regulation=-.001,
                psrr_1khz_db=50., psrr_1mhz_db=40., supply_power_w=-.0001,
                tempco_ppm_c=1200 if corner == "TT" else None, min_supply_v=1.,
                noise_1khz_vrthz=1e-6, noise_vrms=.0001, startup_time_s=2e-7)


def test_required_limits_are_checked_per_corner():
    rows = [bandgap(c, t) for c, t in performance.TEMPERATURES.items()]
    assert all(r["passed"] for r in performance.assess("bandgap", rows))
    rows[0]["ref_span_v"] = None
    rows[1].update(ref_v=.10, line_regulation=-.05, noise_vrms=float("nan"))
    rows[2]["functionality"] = "nonfunctional"
    results = performance.assess("bandgap", rows)
    assert not any(r["passed"] for r in results)
    assert results[0]["missing"] == ["ref_span_v"]
    assert results[1]["missing"] == ["noise_vrms"]
    assert results[1]["outside"] == ["ref_v", "line_regulation"]
    with pytest.raises(ValueError, match="corners"):
        performance.assess("bandgap", [rows[0], rows[1], rows[1]])


def test_feedback_probe_preserves_distinct_rc_nodes():
    c = SimpleNamespace(topology="git_lead_direct", ports=["OUT", "VSS"],
                        passives=[SimpleNamespace(name="CLEAD")])
    core = (".subckt flat OUT VSS\nR0 FB G 2\nRstrip1 OUT FB 10000\nCunit1 OUT FB 1p\n"
            "X1 N G S S pmos\nX2 N G S S pmos\n.ends\nXdut OUT 0 flat")
    result = performance._feedback(core, {"FB": "FB"}, c)
    assert result.count("N loop_sense S S pmos") == 2
    assert "Vloop G loop_sense 0" in result and "R0 FB G 2" in result
    with pytest.raises(ValueError, match="ambiguous"):
        performance._feedback(core.replace("X2 N G", "X2 N FB"), {"FB": "FB"}, c)


def test_interactive_measurement_checks_header_temperature_and_completion(tmp_path):
    (tmp_path / "t.sp").write_text(".measure ac row_id param='rid'\n.measure ac unity_hz when vdb(out)=0 fall=1\n")
    (tmp_path / "t.lis").write_text("***** hspice job concluded\n")
    raw = "$DATA1\n$OPTION\n.TITLE 'circuit'\nrow_id unity_hz temper alter#\n1 1000000 25 1\n"
    (tmp_path / "t.ma0").write_text(raw)
    assert performance.read_bench(tmp_path, "t", "ota", 25) == {"unity_hz": 1e6}
    with pytest.raises(ValueError, match="temperature"):
        performance.read_bench(tmp_path, "t", "ota", -40)
    (tmp_path / "t.lis").write_text("**error** job aborted")
    with pytest.raises(ValueError, match="failed"):
        performance.read_bench(tmp_path, "t", "ota", 25)


@pytest.mark.parametrize("pdk", ["freepdk45", "asap7", "icsprout55"])
def test_channel_rc_recovers_drawn_network(pdk, tmp_path):
    pytest.importorskip("klayout.db")
    w = {"freepdk45": 250, "asap7": 3, "icsprout55": 320}[pdk]
    sizes = dict(inp=w, mir=w, tail=w, drive=w, vb=.32, ccpf=.68)
    d = circuit.Design("phase1", "ldo", "pmos_feedback", pdk, None, sizes)
    block = build._generate(d, tmp_path, True, False)
    model = {"length_nm": TECHS[pdk].length, "models": {"nmos": "nfet", "pmos": "pfet"}}
    args = block.network, model, block.gds, block.record
    core, probes, stats = channel_rc.extract(*args)
    assert stats["routing_length_nm"] == block.record["routing_length_nm"]
    assert stats["wire_r"] == core.count("Rwire") > 0
    assert stats["wire_c"] == core.count("Cwire") > 0
    assert stats["channel_cap_f"] > 0 and probes["OUT"] == "OUT"
    assert "Vloop" in performance._feedback(core, probes, block.network)
    (block.gds.parent / "plan.json").write_text("{}")
    with pytest.raises(ValueError, match="plan"):
        channel_rc.extract(*args)


def test_channel_rc_uses_length_width_and_contacts():
    resistance, cap = channel_rc.segment("freepdk45", 2, 100, 1000)
    assert resistance == 2.5 and cap == pytest.approx(5.44036e-17, abs=1e-24)
    assert channel_rc.segment("freepdk45", 2, 100, 2000, 1) == (10., 2 * cap)
    assert channel_rc.segment("freepdk45", 2, 200, 1000)[0] == resistance / 2


def test_extended_ota_range_requires_grid_agreement(tmp_path, monkeypatch):
    vd = 1.8
    gain = 10 ** (-1/20)
    sizes = dict(inp=600, mir=900, tail=1100, minp=1, mmir=1, mtail=1, vb=.35)
    rows = [{"corner": corner, "temperature_c": temp, "vdd_v": vd, "functionality": "functional",
             "missing": ["p1db_v"], "errors": {}} for corner, temp in performance.TEMPERATURES.items()]
    for row in rows:
        ck = row["corner"]
        (tmp_path / f"{ck}.inc").write_text("* models\n")
        (tmp_path / f"{ck}_ota_static.sp").write_text(".ends device\n")

    def run(directory, tasks, exe):
        for key, corner, _ in tasks:
            deck = (directory / f"{key}.sp").read_text()
            assert "Xdrive ip im out bias vdd 0 device" in deck
            assert " SWEEP DATA" not in deck

    def read(directory, key, test, temp):
        if directory.name == "clamp":
            grid = {i: i / 1000 for i in (2, 200, 300, 400, 500, 600, 700)}
        else:
            grid = {1: .002, **{i+2: .2 + i / 200 for i in range(21)}}
        values = {}
        for i, x in grid.items():
            current = vd * x * (1 if x < .2 else gain + .25 - x) / 1000
            values[f"pos{i}"], values[f"neg{i}"] = current, -current
        if temp == 125 and key.endswith("_1"):
            values["pos2"] *= 2  # disagreement with the independent scan
        return values

    monkeypatch.setattr(performance, "execute", run)
    monkeypatch.setattr(performance, "read_bench", read)
    result = performance.extend_clamp(tmp_path, rows, sizes, "mock")
    assert result[0]["p1db_v"] == pytest.approx(.25 * vd)
    assert "p1db_v" in result[1]["missing"]
    assert not any(r["passed"] for r in result)  # Other required readings are still missing.


def test_performance_ranking_never_trades_a_pass_for_area():
    from benchmarks.report_analog import rank

    good = dict(full_pass=True, functional_corners=3, passing_corners=3, errors=0,
                missing=0, outside=0, area_um2=100., gds_sha256="a")
    small = dict(good, area_um2=80.)
    failure = dict(good, full_pass=False, area_um2=5., outside=1, passing_corners=2)
    assert rank([small]) < rank([good]) < rank([failure])


def test_range_probe_order_and_grid(tmp_path):
    import numpy as np

    path = tmp_path / "TT_opamp_range.dat"
    x = np.linspace(0, 1, 21)
    values = np.column_stack([x, 2 * x, x + .1])
    np.savetxt(path, values)
    samples = performance._read_range(path)
    assert (samples["v_neg"], samples["v_pos"], samples["s10"]) == (.1, 1.1, 1.)
    for wrong in (values[::-1], values[:-1], values[:, :2], values * np.nan):
        np.savetxt(path, wrong)
        with pytest.raises(ValueError, match="range"):
            performance._read_range(path)


def test_hspice_retries_only_license_checkout(tmp_path, monkeypatch):
    calls = []

    def run(work, log, command, *, timeout):
        calls.append(command)
        if len(calls) == 1:
            (work / log).write_text("Check out HSPICE license failed")
            raise RuntimeError("no license")
        return " ****** PrimeSim HSPICE -- run\nhspice job concluded\n"

    monkeypatch.setattr(performance.tools, "run", run)
    performance.execute(tmp_path, [("TT_ota", "TT", "ota")], "hspice")
    assert len(calls) == 2 and (tmp_path / "checkout-0.log").is_file()
    assert "job concluded" in (tmp_path / "TT_ota.lis").read_text()


def test_unpublished_trial_uses_released_grid_and_fixture_bounds():
    data = dict(pdk="asap7", topology="ag_direct", category="ldo", phase="phase1", design_id=None,
                sizes=dict(inp=12, mir=9, tail=1, drive=9, vb=.24, ccpf=.68))
    trial = performance.trial_design(data)
    assert trial.design_id is None and not trial.corners
    for update in (dict(inp=13), dict(vb=.12), dict(ccpf=.73), dict(tail=True)):
        with pytest.raises(ValueError, match="trial"):
            performance.trial_design(dict(data, sizes=dict(data["sizes"], **update)))
    with pytest.raises(ValueError, match="released analog"):
        performance.trial_design(dict(data, design_id="0" * 64))
