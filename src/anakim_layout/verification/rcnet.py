"""Adapt Magic's flat extraction to the released models and check its connectivity."""

from collections import defaultdict
from dataclasses import replace
import heapq
import math
import re

from anakim_layout.devices.passives import resistance
from anakim_layout.tech import TECHS
from .extraction import check_network


def dc_network(core):
    """Eliminate open capacitors and passive junctions in a checked DC-only core."""
    header, *devices, end, call = core.splitlines()
    fixed = set(header.split()[2:])
    kept, wires = [], defaultdict(dict)

    def connect(a, b, g):
        if a != b:
            wires[a][b] = wires[b][a] = wires[a].get(b, 0) + g

    for line in devices:
        if line.startswith("X"):
            fixed.update(line.split()[1:5])
            kept.append(line)
        elif line.startswith("R"):
            _, a, b, ohm = line.split()
            connect(a, b, 1 / float(ohm))
        elif not line.startswith("C"):
            raise ValueError(f"unknown element in DC core: {line}")

    # Exact star-mesh transformation in minimum-degree order. Retain high
    # degree junctions intact to limit fill-in. No conductances are truncated.
    queue = [(len(links), node) for node, links in wires.items() if node not in fixed]
    heapq.heapify(queue)
    while queue:
        degree, node = heapq.heappop(queue)
        if degree > 30:
            break
        if node not in wires or len(wires[node]) != degree:
            continue
        links = list(wires.pop(node).items())
        total = sum(g for _, g in links)
        for i, (a, g) in enumerate(links):
            del wires[a][node]
            for b, h in links[:i]:
                connect(a, b, g * h / total)
        for a, _ in links:
            if a not in fixed:
                heapq.heappush(queue, (len(wires[a]), a))
    pairs = [(a, b, 1/g) for a, links in wires.items() for b, g in links.items() if a < b]
    reduced = [f"Rdc{i} {a} {b} {r}" for i, (a, b, r) in enumerate(pairs)]
    return "\n".join([header, *kept, *reduced, end, call])


def _nm(value, pdk):
    # Magic uses micrometres with SKY130's scale=1u and engineering units
    # on GF180. Long poly resistor strips can be printed in millimetres.
    if pdk == "gf180mcu":
        if value[-1:] not in ("u", "m"):
            raise ValueError(f"expected geometry in um or mm, got {value}")
        return round(float(value[:-1]) * (1_000_000 if value.endswith("m") else 1000))
    return round(float(value) * 1000)


def _strip(tech, model, params):
    """Treat each intentional poly strip as its nominal LVS resistance."""
    sky = re.fullmatch(r"sky130_fd_pr__res_high_po_(\d+p\d+)", model)
    if tech.name == "sky130" and sky:
        width = _nm(sky[1].replace("p", "."), tech.name)
        length = _nm(params["l"], tech.name)
    elif tech.name == "sky130" and model == "sky130_fd_pr__res_generic_l1":
        width, length = _nm(params["w"], tech.name), _nm(params["l"], tech.name)
    elif tech.name == "gf180mcu" and model in ("ppolyf_u", "ppolyf_s"):
        width = _nm(params["r_width"], tech.name)
        length = _nm(params["r_length"], tech.name)
    else:
        raise ValueError(f"unsupported extracted device {model}")
    style = "RLO" if model in ("ppolyf_s", "sky130_fd_pr__res_generic_l1") else "RHI"
    return resistance(next(s for s in tech.resistors if s.name == style), width, 1, length)


def _mim(tech, model, params):
    if tech.name == "sky130" and model == "sky130_fd_pr__cap_mim_m3_1":
        w, h = params["w"], params["l"]
    elif tech.name == "gf180mcu" and model == "cap_mim_2f0_m4m5_noshield":
        w, h = params["c_width"], params["c_length"]
    else:
        raise ValueError(f"unsupported capacitor {model}")
    w, h = _nm(w, tech.name) / 1000, _nm(h, tech.name) / 1000
    return tech.mim["area"] * w * h + tech.mim["edge"] * 2 * (w + h)


def _components(wires, ports):
    """Collapse interconnect for comparison only. Preserve named pins as representatives."""
    parents = {}

    def root(node):
        while node in parents:
            node = parents[node]
        return node

    for a, b in wires:
        a, b = root(a), root(b)
        if a == b:
            continue
        if a in ports and b in ports:
            raise ValueError(f"short between {a} and {b}")
        if a in ports:
            a, b = b, a
        parents[a] = b
    return root


def adapt(spice, c, models, *, probes=None):
    """Return a checked ngspice DUT, including the instance in extracted port order."""
    tech = TECHS[c.pdk]
    if c.pdk == "sky130":
        kinds = {model: kind for kind, model in models.items()}
    elif c.pdk == "gf180mcu":
        kinds = {"nfet_03v3": "nmos", "pfet_03v3": "pmos"}
    else:
        raise ValueError(f"no Magic netlist adapter for {c.pdk}")
    spice = re.sub(r"\n\+\s*", " ", spice)
    lines = [s.split() for s in spice.splitlines() if s.strip() and not s.startswith("*")]
    header, *devices, end = lines
    ports = header[2:]
    if (header[:2] != [".subckt", "flat"] or end != [".ends"]
            or sorted(ports) != sorted(c.ports)):
        raise ValueError("incomplete Magic subcircuit or wrong ports")
    out = [" ".join(header)]
    wires, strips, mos, mim = [], [], [], []
    seen = set()
    caps = []
    for fields in devices:
        name = fields[0]
        if name.lower() in seen:
            raise ValueError(f"duplicate Magic element {name}")
        seen.add(name.lower())
        if name.startswith("R") and len(fields) > 4:
            _, a, b, model, *params = fields
            value = _strip(tech, model, dict(p.split("=") for p in params))
            strips.append((a, b, value))
            fields = [f"Rstrip{name}", a, b, str(value)]
        elif name.startswith("R"):
            _, a, b, r = fields
            if not math.isfinite(float(r)) or float(r) <= 0:
                raise ValueError(f"invalid resistance {r}")
            wires.append((a, b))
        elif name.startswith("C"):
            _, a, b, value = fields
            if value == "0":  # Magic can round tiny coupling terms to zero.
                continue
            cap = float(value[:-1])
            if not math.isfinite(cap) or cap <= 0 or value[-1] not in "fp":
                raise ValueError(f"invalid capacitance {value}")
            caps.append((a, b, cap * (1e-15 if value.endswith("f") else 1e-12)))
        elif name.startswith("X") and "cap_mim" in fields[3]:
            _, a, b, model, *params = fields
            value = _mim(tech, model, dict(p.split("=") for p in params))
            mim.append((a, b, value))
            fields = [f"Cunit{name}", a, b, str(value)]
        elif name.startswith("X") and fields[5] in kinds:
            _, d, g, s, body, model, *params = fields
            kind = kinds[model]
            geometry = dict(p.split("=") for p in params)
            if len(params) != 6 or set(geometry) != {"l", "w", "as", "ad", "ps", "pd"}:
                raise ValueError(f"expected one MOS finger with junction geometry on {name}")
            if _nm(geometry["l"], c.pdk) != tech.length:
                raise ValueError("wrong channel length in RC network")
            mos.append((kind, _nm(geometry["w"], c.pdk), g, body, s, d))
            fields[5] = models[kind]
        elif name.startswith("X"):
            _, a, b, _, model, *params = fields
            value = _strip(tech, model, dict(p.split("=") for p in params))
            strips.append((a, b, value))
            fields = [f"Rstrip{name}", a, b, str(value)]
        else:
            raise ValueError(f"unexpected Magic element {name}")
        out.append(" ".join(fields))
    if not caps or not wires:
        raise ValueError("missing interconnect R or C")
    root = _components(wires, ports)
    units = defaultdict(float)
    for a, b, value in mim:
        units[frozenset((root(a), root(b)))] += value
    # Metal plate capacitors have no explicit device in Magic. The verified
    # GDS supplies their dimensions and Magic includes them in coupling C.
    plates = [p for p in c.passives if p.kind == "C" and p.value < tech.mim["minimum"]]
    explicit = replace(c, passives=[p for p in c.passives if p not in plates])
    mapping = check_network(explicit, [(k, w, root(g), root(b), root(s), root(d)) for k, w, g, b, s, d in mos],
                            [(root(a), root(b), r) for a, b, r in strips], units)
    if plates:
        actual, required = defaultdict(float), defaultdict(float)
        for a, b, value in caps:
            actual[frozenset((mapping.get(root(a)), mapping.get(root(b))))] += value
        for p in plates:
            required[frozenset((p.a, p.b))] += p.value
        for pair, value in required.items():
            if actual[pair] < .99 * value:
                raise ValueError(f"missing plate coupling on {sorted(pair)}: {actual[pair]} vs {value}")
    if probes is not None:
        probes.update({name: node for node, name in mapping.items()})
    pins = " ".join("0" if p == "VSS" else p for p in ports)
    out.extend([".ends", f"Xdut {pins} flat"])
    return "\n".join(out), dict(fingers=len(mos), strips=len(strips), wire_r=len(wires), wire_c=len(caps))
