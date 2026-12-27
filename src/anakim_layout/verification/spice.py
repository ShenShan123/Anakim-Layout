"""Verified model cards, reference devices and batch ngspice execution."""

from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

from anakim_layout import reference
from anakim_layout.circuit import ANAKIM


def _bins(text, widths, length):
    """Retain every applicable bin, including both neighbors of an exact boundary."""
    pieces = re.split(r"(?=^\.model |^\.ends )", text, flags=re.M)
    selected, found = [], set()
    for piece in pieces:
        if piece.startswith(".model "):
            limits = re.findall(r"\b[lw]m(?:in|ax)\s*=\s*(\S+)", piece)
            low, high, narrow, wide = (float(v) * 1e9 for v in limits)
            matches = {w for w in widths if narrow - .001 <= w <= wide + .001
                       and low - .001 <= length <= high + .001}
            if not matches:
                continue
            found.update(matches)
        selected.append(piece)
    if found != set(widths):
        raise ValueError("unmatched SKY130 geometry bin")
    return "".join(selected)


@lru_cache
def model_cards(pdk, corner, revision, widths=()):
    """Use the exact released MOS cards, including the PMOS card included by SKY130."""
    cfg = json.loads((ANAKIM / f"configs/pdks/{pdk}.json").read_text())
    if cfg["revision"] != revision:
        raise ValueError("layout and transistor model revisions differ")
    local = ANAKIM / "configs/local/pdks.json"
    paths = json.loads(local.read_text()) if local.exists() else {}
    root = Path(paths.get(pdk, ANAKIM / "pdks" / pdk / revision))
    pins = json.loads((ANAKIM / "configs/pdks/checksums.json").read_text())[pdk]
    section = cfg["corners"][corner]
    names = [name.format(corner=section) for name in cfg["files"]]
    files = [root / name for name in names]
    for name, path in zip(names, files):
        if not root.is_absolute() or sha256(path.read_bytes()).hexdigest() != pins[name]:
            raise ValueError(f"unverified model card {path}")
    if pdk == "sky130":
        cards = [".option scale=1u tnom=27", ".param mc_mm_switch=0 mc_pr_switch=0",
                 *(f'.include "{path}"' for path in files[:-1])]
        if widths:
            # ngspice expands all bins per subcircuit instance. Limit that
            # expansion for large arrays without modifying any model parameter.
            for i in (1, 3):
                text = files[i].read_text()
                if i == 3:
                    include = f'.include "{files[-1].name}"'
                    if text.count(include) != 1:
                        raise ValueError("unexpected SKY130 PMOS include")
                    text = text.replace(include, files[-1].read_text())
                cards[i + 2] = _bins(text, widths, cfg["length_nm"])
    elif pdk == "gf180mcu":
        cards = [f'.include "{files[0]}"', ".param sw_stat_global=0 sw_stat_mismatch=0",
                 f'.lib "{files[1]}" {section}']
    else:
        raise ValueError(f"no ngspice adapter for {pdk}")
    return cfg, "\n".join(cards)


def schematic(c, cfg):
    """Build the physical part of the schematic independently from dut.sp."""
    lines = [".subckt schematic " + " ".join(c.ports)]
    for element in reference.elements(c.topology, c.sizes):
        if element[0] == "M":
            _, name, d, g, s, b, kind, width, count = element
            length = cfg["length_nm"]
            geom = (f"w={width/1000} l={length/1000}" if c.pdk == "sky130"
                    else f"w={width}n l={length}n")
            for i in range(count):
                lines.append(f"X{name}_{i} {d} {g} {s} {b} {cfg['models'][kind]} {geom}")
        elif element[0] in ("R", "C"):
            _, name, a, b, value = element
            lines.append(f"{element[0]}{name} {a} {b} {value}")
        else:
            raise ValueError(f"unsupported device {element}")
    pins = " ".join("0" if p == "VSS" else p for p in c.ports)
    return "\n".join([*lines, ".ends", f"Xdut {pins} schematic"])


class TimestepError(RuntimeError):
    """A transient failed at the requested time step."""


def run(work, bench, contents, ngspice, *, timeout=600):
    deck = work / f"{bench}.cir"
    deck.write_text(contents)
    log = work / f"{bench}.log"
    with log.open("w") as stream:
        run = subprocess.run([ngspice, "-n", "-b", deck.name], cwd=work,
                             stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
    output = log.read_text()
    if "timestep too small" in output.lower():
        raise TimestepError(f"ngspice timestep too small, inspect {log}")
    if run.returncode or re.search(r"error:|fatal|simulation\(s\) aborted", output, re.I):
        raise RuntimeError(f"ngspice failed, inspect {log}")
