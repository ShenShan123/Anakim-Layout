"""Check both batch file conventions and the values KLayout writes before reduction."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from anakim_layout.tech import SKY130
from anakim_layout.verification import batch, klayout


PORTS = ["IN", "OUT"]
GROUP = ["NMOS", 1, 150, 1]
REFERENCE = ".SUBCKT CELL IN OUT\n.ENDS CELL\n"
DATABASE = "#%lvsdb-klayout\nX(CELL CELL 1)\n"


def report(**changes):
    return dict(matched=True, unknown_resistors=0, pins=PORTS, fingers=[GROUP]) | changes


def assert_invalid(result):
    assert result["clean"] is False
    assert result["error"]
    assert not klayout.retryable_mismatch(result)


@pytest.fixture
def read(tmp_path):
    sch, db, ext = (tmp_path / name for name in ("reference.cir", "lvs.lvsdb", "extracted.cir"))
    sch.write_text(REFERENCE)
    db.write_text(DATABASE)
    ext.write_text(REFERENCE)

    def parse(data, expected=None, ports=PORTS):
        return klayout.read_result(json.dumps(data), [GROUP] if expected is None else expected, ports, sch, db, ext)

    return parse


@pytest.mark.parametrize("index,value", [
    (1, True), (3, True),
    (1, 1.0), (2, 150.0), (3, 1.0),
    (1, 0), (2, -1), (3, 0),
    (1, "1"), (0, "BJT"),
])
def test_invalid_finger_fields(read, index, value):
    row = GROUP.copy()
    row[index] = value
    assert_invalid(read(report(fingers=[row])))


@pytest.mark.parametrize("row", [None, {}, "abcd", GROUP[:-1], GROUP + [1]])
def test_invalid_finger_row(read, row):
    assert_invalid(read(report(fingers=[row])))


@pytest.mark.parametrize("name", [None, 7, "", ["OUT"]])
def test_invalid_pin(read, name):
    assert_invalid(read(report(pins=["IN", name])))


def test_reordered_pins_and_indistinguishable_groups(read):
    assert read(report(pins=PORTS[::-1], fingers=[GROUP, GROUP]), [GROUP, GROUP])["clean"]
    assert read(report(), ports=set(PORTS))["clean"]


@pytest.mark.parametrize("change,reason", [
    (dict(pins=["IN", "OTHER"]), "pins"),
    (dict(fingers=[["NMOS", 2, 150, 1]]), "finger widths or counts differ"),
    (dict(fingers=[["NMOS", 1, 150, 2]]), "finger widths or counts differ"),
])
def test_real_mismatches(read, change, reason):
    result = read(report(**change))
    assert result["error"] is None and not result["clean"]
    assert reason in result["reasons"][0] and not klayout.retryable_mismatch(result)


def test_only_genuine_netlist_mismatch_can_retry(read):
    assert klayout.retryable_mismatch(read(report(matched=False)))
    assert_invalid(read(report(matched=False, fingers=[["NMOS", 1, 150, True]])))


def test_no_stale_standalone_outputs(tmp_path, monkeypatch):
    def run(script, log, timeout, **kwargs):
        log.write_text("RESULT " + json.dumps(report()) + "\n")

    monkeypatch.setattr(klayout, "_klayout", run)
    (tmp_path / "lvs.lvsdb").write_text(DATABASE)
    (tmp_path / "extracted.cir").write_text(REFERENCE)
    assert_invalid(klayout.lvs(SKY130, tmp_path / "cell.gds", REFERENCE, [GROUP], PORTS, tmp_path))


@pytest.mark.parametrize("library", [False, True], ids=["sweep", "library"])
@pytest.mark.parametrize("fault", ["database", "extraction", "malformed"])
def test_partial_rerun(tmp_path, monkeypatch, library, fault):
    # Simulate a complete run followed by a partial rerun in the same directory.
    circuit = SimpleNamespace(mos=[], ports=PORTS, passives=[])
    cases = []
    for name in ("left", "middle", "right"):
        folder = tmp_path / name
        folder.mkdir()
        stem = folder / "block"
        (folder / ("reference.cir" if library else "block.cir")).write_text(REFERENCE)
        cases.append((stem, circuit))

    def run(script, log, timeout, *, manifest, **kwargs):
        lines = []
        for i, (_, sch, db, ext) in enumerate(json.loads(manifest.read_text())):
            assert Path(sch).read_text() == REFERENCE
            problem = fault if rerun and i == 1 else None
            if problem != "database":
                Path(db).write_text(DATABASE)
            if problem != "extraction":
                Path(ext).write_text(REFERENCE)
            pins = ["IN", ""] if problem == "malformed" else PORTS
            lines.append("RESULT " + json.dumps(report(pins=pins, fingers=[])))
        log.write_text("\n".join(lines) + "\n")

    monkeypatch.setattr(klayout, "_klayout", run)
    for rerun in (False, True):
        first, middle, last = batch.run_lvs(SKY130, tmp_path, cases, library=library)
        assert first["clean"] and last["clean"]
        if rerun:
            assert_invalid(middle)
        else:
            assert middle["clean"]


@pytest.mark.skipif(not klayout.available(), reason="requires KLayout")
def test_missing_output_does_not_abort_live_batch(tmp_path, monkeypatch):
    deck = tmp_path / "partial.lvs"
    deck.write_text(f"""
File.write($db, {json.dumps(DATABASE)})
File.write($ext, {json.dumps(REFERENCE)}) unless File.basename($input) == 'middle.gds'
puts 'RESULT {json.dumps(report(fingers=[]))}'
""")
    monkeypatch.setattr(klayout, "LVS_DECK", deck)
    cases = []
    for name in ("left", "middle", "right"):
        stem = tmp_path / name
        stem.with_suffix(".cir").write_text(REFERENCE)
        stem.with_suffix(".extracted.cir").write_text(REFERENCE)
        cases.append((stem, SimpleNamespace(mos=[], ports=PORTS, passives=[])))
    left, middle, right = batch.run_lvs(SKY130, tmp_path, cases)
    assert left["clean"] and right["clean"]
    assert_invalid(middle)


@pytest.mark.parametrize("failure", ["exit code -9", "timeout after 602 s"])
def test_missing_file_diagnostic_cannot_mask_process_failure(tmp_path, monkeypatch, failure):
    def run(script, log, timeout, *, manifest, **kwargs):
        ((gds, _, db, _),) = json.loads(manifest.read_text())
        log.write_text(f"ERROR: RuntimeError: Missing {db} for {gds}\nRESULT {json.dumps(report())}\n")
        return failure

    monkeypatch.setattr(klayout, "_klayout", run)
    with pytest.raises(RuntimeError, match=failure):
        circuit = SimpleNamespace(mos=[], ports=PORTS, passives=[])
        list(batch.run_lvs(SKY130, tmp_path, [(tmp_path / "block", circuit)]))
