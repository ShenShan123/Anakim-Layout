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

import gdstk

from anakim_layout.tech import Tech

DECKS = Path(__file__).resolve().parent / "decks"
KLAYOUT = os.environ.get("KLAYOUT", "klayout")
DRC_DECKS = {
    "sky130": (DECKS / "sky130.lydrc", {}),
    "gf180mcu": (DECKS / "gf180mcu.drc", dict(run_mode="flat", metal_top="9K", metal_level="5LM", mim_option="B", thr=1)),
    "freepdk45": (DECKS / "freepdk45.drc", {}),
    "asap7": (DECKS / "asap7.drc", {}),
    "icsprout55": (DECKS / "icsprout55.drc", {}),
}
LVS_DECK = DECKS / "anakim.lvs"
# Distinct rule names emitted by the packaged decks with the options above.
RULE_COUNTS = {"sky130": 381, "gf180mcu": 696, "freepdk45": 80, "asap7": 161, "icsprout55": 91}
# Sanity checks on the FEOL, interconnect, capacitor and grid sections.
REQUIRED_RULES = {
    "sky130": {"licon.7", "m1.1", "m1.2", "via.4a", "capm.3", "m1_OFFGRID"},
    "gf180mcu": {"DF.14_3.3V", "M2.1", "M2.2a", "V2.3b", "MIMTM.3", "metal2_OFFGRID"},
    "freepdk45": {"WELL.1", "VT.1", "ACTIVE.4", "POLY.1", "CONTACT.1", "METAL2.1", "METAL2.2",
                  "METAL2.4", "METAL2.9", "PLATE.1", "POLYRES.1", "metal2_OFFGRID"},
    "asap7": {"FIN.W.1", "GATE.W.1", "ACTIVE.W.1", "SDT.W.1", "M2.W.1", "V2.AUX.1",
              "RVT.1", "RES.1", "PLATE.1"},
    "icsprout55": {"ACT.W", "NW1.TAP", "POLY.W", "CT.LAND", "M2.W", "M2.S", "M2_OFFGRID",
                   "V2.M2", "V2.M3", "POLYRES.BODY", "PLATE.1"},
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
    if tech.name in ("freepdk45", "asap7", "icsprout55"):
        options = dict(options, process_data=_process_data(tech))
    report, log = work / "drc.lyrdb", work / "drc.log"
    report.unlink(missing_ok=True)
    error = _klayout(script, log, timeout, input=gds, report=report, **options)
    if error is None:
        try:
            root = ElementTree.parse(report).getroot()
            rules = {c.text for c in root.findall("./categories//category/name") if c.text}
            counts = Counter(i.findtext("category", "").strip("'") for i in root.iter("item"))
            if root.tag != "report-database" or not root.findtext("top-cell") or root.find("items") is None:
                error = "incomplete DRC report"
            elif missing := REQUIRED_RULES[tech.name] - rules:
                error = f"missing DRC rules {sorted(missing)}"
            elif len(rules) != RULE_COUNTS[tech.name]:
                error = f"expected {RULE_COUNTS[tech.name]} DRC rules, found {len(rules)}"
            elif [c.name for c in gdstk.read_gds(str(gds)).top_level()] != [root.findtext("top-cell")]:
                error = "DRC report does not match the GDS top cell"
        except (OSError, RuntimeError, ElementTree.ParseError) as exc:
            error = f"invalid DRC report: {exc}"
    if error:
        return dict(clean=False, error=error, violations={})
    return dict(clean=not counts, error=None, violations=dict(counts), rules=len(rules))


def _process_data(tech: Tech) -> str:
    """Pass layer numbers and nominal model coefficients to KLayout."""
    capacitors = {"CPLT": [tech.plate["area"], tech.plate["edge"]]}
    if tech.mim:
        capacitors["CMIM"] = [tech.mim["area"], tech.mim["edge"]]
    data = {
        "name": tech.name,
        "layers": {**tech.layers, "marker": tech.marker},
        "resistors": {r.name: r.widths for r in tech.resistors},
        "capacitors": capacitors,
    }
    if tech.fin_pitch:
        data.update(fin_pitch=tech.fin_pitch, fin_width=tech.mos.fin_width)
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def deck_info(tech: Tech) -> dict:
    """Identify the exact rule files and run settings behind a verification sweep."""
    script, options = DRC_DECKS[tech.name]
    data_hash = sha256(_process_data(tech).encode()).hexdigest()
    drc = {"file": script.name, "sha256": sha256(script.read_bytes()).hexdigest(), "options": options}
    if tech.name in ("freepdk45", "asap7", "icsprout55"):
        drc["process_data_sha256"] = data_hash
    return {
        "drc": drc,
        "lvs": {"file": LVS_DECK.name, "sha256": sha256(LVS_DECK.read_bytes()).hexdigest(),
                "process_data_sha256": data_hash},
    }


def lvs(tech: Tech, gds: Path, reference: str, expected_fingers: list, ports: list, work: Path, timeout: int = 600) -> dict:
    """Compare against the reference netlist, then check pin names and the width and count of every finger group."""
    work, gds = Path(work).resolve(), Path(gds).resolve()
    work.mkdir(parents=True, exist_ok=True)
    sch, log = work / "reference.cir", work / "lvs.log"
    sch.write_text(reference)
    result = _compare(LVS_DECK, tech, gds, sch, log, expected_fingers, ports, timeout)
    if not retryable_mismatch(result):
        return result
    # KLayout can choose an inconsistent pairing when two adjacent ladder
    # values fit the same 1% tolerance window. Retry with stricter R matching
    # only. Keep the original comparison and all other checks intact.
    values = sorted({float(s.split()[3]) for s in reference.splitlines() if s.startswith("R")})
    if not any(b < 1.02 * a for a, b in zip(values, values[1:])):
        return result
    original = 'tolerance(r, "R", :relative => 0.01)'
    text = LVS_DECK.read_text()
    if text.count(original) != 1:
        return result
    initial = work / "initial"
    initial.mkdir(exist_ok=True)
    for path in (log, work / "lvs.lvsdb", work / "extracted.cir"):
        path.replace(initial / path.name)
    strict = work / "strict.lvs"
    strict.write_text(text.replace(original, 'tolerance(r, "R", :relative => 0.005)'))
    result = _compare(strict, tech, gds, sch, log, expected_fingers, ports, timeout)
    result["resistor_tolerance"] = 0.005
    result["deck_sha256"] = sha256(strict.read_bytes()).hexdigest()
    return result


def _compare(deck, tech, gds, sch, log, expected_fingers, ports, timeout):
    work = log.parent
    db, ext = work / "lvs.lvsdb", work / "extracted.cir"
    for path in (db, ext):
        path.unlink(missing_ok=True)
    error = _klayout(deck, log, timeout, input=gds, sch=sch, db=db, ext=ext, process_data=_process_data(tech))
    text = log.read_text(errors="replace")
    found = re.findall(r"^RESULT (.*)$", text, re.M)
    if error is None and len(found) != 1:
        error = f"expected one LVS result, found {len(found)}"
    if error is None:
        return read_result(found[0], expected_fingers, ports, sch, db, ext, fin_pitch=tech.fin_pitch)
    return dict(clean=False, error=error, reasons=re.findall(r"^ERROR.*$", text, re.M)[:3])


def retryable_mismatch(result):
    """Only retry an ambiguous correspondence, never missing evidence or wrong device sizes."""
    return result["error"] is None and result["reasons"] in (["netlists differ"], ["LVS database errors"])


def read_result(text, expected_fingers, ports, sch, db, ext, *, fin_pitch=None):
    """KLayout can return a match while recording explicit net pairing errors in the database."""
    try:
        result = compare_result(json.loads(text), expected_fingers, ports)
        if fin_pitch:
            if type(result.get("bad_fins")) is not bool:
                raise ValueError("missing fin geometry check")
            # KLayout compares MOS4 W. Also check the source NFIN annotation
            # so a changed fin count cannot hide behind an unchanged W.
            for line in sch.read_text().splitlines():
                if line.startswith("M"):
                    fields = dict(s.split("=") for s in line.split()[6:])
                    fins = int(fields["NFIN"])
                    if fins < 1 or fields["W"] != f"{fins * fin_pitch / 1000:.4f}U":
                        raise ValueError("inconsistent NFIN and drawn width")
        database = db.read_bytes()
        extracted = ext.read_bytes()
        if not database.startswith(b"#%lvsdb-klayout") or not database.rstrip().endswith(b")") or not extracted:
            raise ValueError("incomplete LVS database or extracted netlist")
        if result["clean"]:
            top = sch.read_bytes().split(maxsplit=2)[1]
            if (b"X(" + top + b" " + top + b" 1" not in database or b".SUBCKT " + top + b" " not in extracted
                    or not extracted.rstrip().endswith(b".ENDS " + top)):
                raise ValueError("LVS evidence does not confirm the reference top cell")
            if b"M(E " in database:
                result.update(clean=False, reasons=["LVS database errors"])
        return result
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        return dict(clean=False, error=f"invalid LVS result: {exc}", reasons=[])


def compare_result(result, expected_fingers, ports):
    """Apply the same pin and finger checks to standalone and batched deck output."""
    if (type(result["matched"]) is not bool or type(result["unknown_resistors"]) is not int
            or not isinstance(result["pins"], list) or not isinstance(result["fingers"], list)):
        raise ValueError("malformed LVS fields")
    if any(not isinstance(pin, str) or not pin.strip() for pin in result["pins"]):
        raise ValueError("invalid LVS pin name")
    # A JSON boolean or integral float can compare equal to an integer count.
    for group in result["fingers"]:
        if (not isinstance(group, list) or len(group) != 4 or group[0] not in ("NMOS", "PMOS")
                or any(type(n) is not int or n <= 0 for n in group[1:])):
            raise ValueError("invalid LVS finger group")
    reasons = []
    if result["matched"] is not True:
        reasons.append("netlists differ")
    if result["unknown_resistors"]:
        reasons.append("resistor of unknown width")
    if result.get("bad_fins"):
        reasons.append("fin geometry differs from active channels")
    if sorted(result["pins"]) != sorted(ports):
        reasons.append(f"pins {sorted(set(result['pins']) ^ set(ports))}")
    if sorted(map(tuple, result["fingers"])) != sorted(map(tuple, expected_fingers)):
        reasons.append("finger widths or counts differ")
    return dict(clean=not reasons, error=None, reasons=reasons, **result)


def finger_groups(circuit, tech: Tech) -> list:
    """Expected [polarity, size per finger, length in nm, count]. Size uses the released unit."""
    groups = Counter()
    for m in circuit.mos:
        groups[(m.kind.upper(), tuple(sorted((m.s, m.d))), m.g, m.b, m.width)] += m.fingers
    return sorted((k[0], k[4], tech.length, n) for k, n in groups.items())


def available() -> bool:
    return shutil.which(KLAYOUT) is not None
