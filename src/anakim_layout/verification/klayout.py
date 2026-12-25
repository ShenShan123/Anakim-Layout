"""DRC and LVS with KLayout. Anything other than a complete, clean report counts as a failure."""

from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import xml.etree.ElementTree as ElementTree

from anakim_layout.tech import Tech

DECKS = Path(__file__).resolve().parent / "decks"
KLAYOUT = os.environ.get("KLAYOUT", "klayout")
DRC_DECKS = {
    "sky130": (DECKS / "sky130.lydrc", {}),
    "gf180mcu": (DECKS / "gf180mcu.drc", dict(run_mode="flat", metal_top="9K", metal_level="5LM", mim_option="B", thr=1)),
}
LVS_DECK = DECKS / "anakim.lvs"
# Sanity checks on the FEOL, interconnect, capacitor and grid sections.
REQUIRED_RULES = {
    "sky130": {"licon.7", "m1.1", "m1.2", "via.4a", "capm.3", "m1_OFFGRID"},
    "gf180mcu": {"DF.14_3.3V", "M2.1", "M2.2a", "V2.3b", "MIMTM.3", "metal2_OFFGRID"},
}


def _klayout(script: Path, log: Path, timeout: int, **variables) -> str | None:
    """Run KLayout and return an error message, or None."""
    command = [KLAYOUT, "-b", "-r", str(script)]
    for key, value in variables.items():
        command += ["-rd", f"{key}={value}"]
    with log.open("w") as stream:
        try:
            code = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout, check=False).returncode
        except subprocess.TimeoutExpired:
            return f"timeout after {timeout} s"
    return None if code == 0 else f"exit code {code}"


def drc(tech: Tech, gds: Path, work: Path, timeout: int = 600) -> dict:
    """Violations by rule. 'clean' is true only for a complete report without violations."""
    work, gds = Path(work).resolve(), Path(gds).resolve()
    work.mkdir(parents=True, exist_ok=True)
    script, options = DRC_DECKS[tech.name]
    report, log = work / "drc.lyrdb", work / "drc.log"
    report.unlink(missing_ok=True)
    error = _klayout(script, log, timeout, input=gds, report=report, **options)
    if error is None:
        try:
            root = ElementTree.parse(report).getroot()
            rules = {c.findtext("name") for c in root.findall("./categories//category")}
            counts = Counter(i.findtext("category", "").strip("'") for i in root.iter("item"))
            if not root.findtext("top-cell") or root.find("items") is None:
                error = "incomplete DRC report"
            elif missing := REQUIRED_RULES[tech.name] - rules:
                error = f"missing DRC rules {sorted(missing)}"
        except (OSError, ElementTree.ParseError) as exc:
            error = f"invalid DRC report: {exc}"
    if error:
        return dict(clean=False, error=error, violations={})
    return dict(clean=not counts, error=None, violations=dict(counts), rules=len(rules))


def _process_data(tech: Tech) -> str:
    """Pass layer numbers and model coefficients to the shared KLayout LVS deck."""
    return json.dumps({
        "name": tech.name,
        "layers": {**tech.layers, "marker": tech.marker},
        "resistors": {r.name: r.widths for r in tech.resistors},
        "capacitors": {"CMIM": [tech.mim["area"], tech.mim["edge"]],
                       "CPLT": [tech.plate["area"], tech.plate["edge"]]},
    }, sort_keys=True, separators=(",", ":"))


def deck_info(tech: Tech) -> dict:
    """Identify the exact rule files and run settings behind a verification sweep."""
    script, options = DRC_DECKS[tech.name]
    return {
        "drc": {"file": script.name, "sha256": sha256(script.read_bytes()).hexdigest(), "options": options},
        "lvs": {"file": LVS_DECK.name, "sha256": sha256(LVS_DECK.read_bytes()).hexdigest(),
                "process_data_sha256": sha256(_process_data(tech).encode()).hexdigest()},
    }


def lvs(tech: Tech, gds: Path, reference: str, expected_fingers: list, ports: list, work: Path, timeout: int = 600) -> dict:
    """Compare against the reference netlist, then check pin names and the width and count of every finger group."""
    work, gds = Path(work).resolve(), Path(gds).resolve()
    work.mkdir(parents=True, exist_ok=True)
    sch, log = work / "reference.cir", work / "lvs.log"
    sch.write_text(reference)
    db, ext = work / "lvs.lvsdb", work / "extracted.cir"
    for path in (db, ext):
        path.unlink(missing_ok=True)
    error = _klayout(LVS_DECK, log, timeout, input=gds, sch=sch, db=db, ext=ext, process_data=_process_data(tech))
    text = log.read_text(errors="replace")
    found = re.search(r"^RESULT (.*)$", text, re.M)
    if error is None and not found:
        error = "no result"
    if error is None and any(not f.is_file() or not f.stat().st_size for f in (db, ext)):
        error = "missing LVS database or extracted netlist"
    if error:
        return dict(clean=False, error=error, reasons=re.findall(r"^ERROR.*$", text, re.M)[:3])
    return compare_result(json.loads(found[1]), expected_fingers, ports)


def compare_result(result, expected_fingers, ports):
    """Apply the same pin and finger checks to standalone and batched deck output."""
    reasons = []
    if not result["matched"]:
        reasons.append("netlists differ")
    if result["unknown_resistors"]:
        reasons.append("resistor of unknown width")
    if sorted(result["pins"]) != sorted(ports):
        reasons.append(f"pins {sorted(set(result['pins']) ^ set(ports))}")
    if sorted(map(tuple, result["fingers"])) != sorted(map(tuple, expected_fingers)):
        reasons.append("finger widths or counts differ")
    return dict(clean=not reasons, error=None, reasons=reasons, **result)


def finger_groups(circuit, tech: Tech) -> list:
    """Expected [polarity, width, length, count], merging devices that share all nets and the same width."""
    groups = Counter()
    for m in circuit.mos:
        groups[(m.kind.upper(), tuple(sorted((m.s, m.d))), m.g, m.b, m.width)] += m.fingers
    return sorted((k[0], k[4], tech.length, n) for k, n in groups.items())


def available() -> bool:
    return shutil.which(KLAYOUT) is not None
