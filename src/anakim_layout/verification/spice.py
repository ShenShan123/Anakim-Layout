"""Verified model cards, reference devices and batch ngspice execution."""

from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

from anakim_layout import reference
from anakim_layout.circuit import ANAKIM, CONFIG
from anakim_layout.tech import ICS55_REVISION, TECHS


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


def ics55_files(root, prefix):
    pins = json.loads((CONFIG / "icsprout55.json").read_text())
    files = {key: root / key for key in pins if key.startswith(prefix)}
    for key, path in files.items():
        if sha256(path.read_bytes()).hexdigest() != pins[key]:
            raise ValueError(f"unverified ICsprout55 input {path}")
    return files


def _sky130(files, widths, length, simulator):
    cards = [".option scale=1u tnom=27", ".param mc_mm_switch=0 mc_pr_switch=0"]
    for i, path in enumerate(files[:-1]):
        if simulator == "ngspice" and (not widths or i not in (1, 3)):
            cards.append(f'.include "{path}"')
            continue
        text = path.read_text()
        if i == 3:
            include = f'.include "{files[-1].name}"'
            if text.count(include) != 1:
                raise ValueError("unexpected SKY130 PMOS include")
            text = text.replace(include, files[-1].read_text())
        if widths and i in (1, 3):
            text = _bins(text, widths, length)
        if simulator != "ngspice":
            # Match the release's deterministic corner translation. Random
            # mismatch is disabled, and both SPICE readers expect quotes.
            text = text.replace("MC_MM_SWITCH*AGAUSS(0,1.0,1)", "0")
            if "agauss(" in text.lower():
                raise ValueError("unexpected SKY130 random expression")
            text = text.replace("{", "'").replace("}", "'")
        cards.append(text)
    return cards


@lru_cache
def model_cards(pdk, corner, revision, widths=(), simulator="ngspice", ics55_root=None, rc=False):
    """Verify the selected model files, including indirect includes."""
    cfg = json.loads((ANAKIM / f"configs/pdks/{pdk}.json").read_text())
    if cfg["revision"] != revision or (pdk == "icsprout55" and revision != ICS55_REVISION):
        raise ValueError("layout and transistor model revisions differ")
    local = ANAKIM / "configs/local/pdks.json"
    paths = json.loads(local.read_text()) if local.exists() else {}
    root = Path(paths.get(pdk, ANAKIM / "pdks" / pdk / revision))
    section = cfg["corners"][corner]
    if pdk == "icsprout55" and simulator == "spectre":
        files = ics55_files(ics55_root or root, "model/spectre/")
        model = files["model/spectre/icsprout_55llulp1225_v1p1_spe.lib"]
        cards = ["simulator lang=spectre", f'include "{model}" section={section}']
        mode = f"{corner.lower()}_dio" if rc else "pre_layout"
        cards.append(f'include "{model}" section={mode}')
        return cfg, "\n".join([*cards, "simulator lang=spice"])
    pins = json.loads((ANAKIM / "configs/pdks/checksums.json").read_text()).get(pdk, cfg.get("sha256"))
    names = [name.format(corner=section) for name in cfg["files"]]
    files = [root / name for name in names]
    for name, path in zip(names, files):
        if not root.is_absolute() or sha256(path.read_bytes()).hexdigest() != pins[name]:
            raise ValueError(f"unverified model card {path}")
    if pdk == "sky130":
        cards = _sky130(files, widths, cfg["length_nm"], simulator)
    elif pdk == "gf180mcu":
        cards = [f'.include "{files[0]}"', ".param sw_stat_global=0 sw_stat_mismatch=0",
                 f'.lib "{files[1]}" {section}']
    elif pdk == "icsprout55" and simulator == "hspice":
        cards = [f".lib '{files[0]}' {section}"]
        if rc:
            ics55_files(root, "model/hspice/")
        mode = f"{corner.lower()}_dio" if rc else "pre_layout"
        cards.append(f".lib '{files[0]}' {mode}")
    elif pdk in ("freepdk45", "asap7") and simulator != "ngspice":
        cards = [f'.include "{path}"' for path in files]
    else:
        raise ValueError(f"no {simulator} adapter for {pdk}")
    return cfg, "\n".join(cards)


def _mos(c, cfg, name, d, g, s, b, kind, width):
    length = cfg["length_nm"]
    if c.pdk == "sky130":
        geom = f"w={width/1000} l={length/1000}"
    elif c.pdk == "asap7":
        geom = f"nfin={width} l={length}n"
    else:
        geom = f"w={width}n l={length}n"
        if c.pdk == "icsprout55":
            geom += " nf=1 mr=1"
    return f"{cfg.get('prefix', 'X')}{name} {d} {g} {s} {b} {cfg['models'][kind]} {geom}"


def _core(c, name, lines):
    pins = " ".join("0" if p == "VSS" else p for p in c.ports)
    return "\n".join([f".subckt {name} " + " ".join(c.ports), *lines, ".ends", f"Xdut {pins} {name}"])


def schematic(c, cfg):
    """Build the physical part of the schematic independently from dut.sp."""
    lines = []
    for element in reference.elements(c.topology, c.sizes):
        if element[0] == "M":
            _, name, d, g, s, b, kind, width, count = element
            name = name.replace(".", "_")
            for i in range(count):
                lines.append(_mos(c, cfg, f"{name}_{i}", d, g, s, b, kind, width))
        elif element[0] in ("R", "C"):
            _, name, a, b, value = element
            lines.append(f"{element[0]}{name.replace('.', '_')} {a} {b} {value}")
        else:
            raise ValueError(f"unsupported device {element}")
    return _core(c, "schematic", lines)


def nominal(c, cfg, gds):
    """Keep the individual drawn fingers, resistor strips and plate values."""
    from . import extraction

    mapping = {}
    mos, edges, caps = extraction.checked_network(TECHS[c.pdk], gds, c, net_map=mapping)

    def node(n):
        return f"gds_{n}" if isinstance(n, int) else n

    lines = [_mos(c, cfg, i, node(d), node(g), node(s), node(b), kind, width)
             for i, (kind, width, g, b, s, d) in enumerate(mos)]
    lines += [f"R{i} {node(a)} {node(b)} {r}" for i, (a, b, r) in enumerate(edges)]
    for i, (pair, cap) in enumerate(caps.items()):
        a, b = sorted(map(node, pair))
        lines.append(f"C{i} {a} {b} {cap}")
    probes = {name: node(n) for n, name in mapping.items()}
    stats = dict(fingers=len(mos), strips=len(edges), wire_r=0, wire_c=0)
    return _core(c, "nominal", lines), probes, stats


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
