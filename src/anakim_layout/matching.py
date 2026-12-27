"""Infer local reflection constraints from the sized schematic."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
import re

from anakim_layout.circuit import graph, net_name


@dataclass(frozen=True)
class Pair:
    left: str
    right: str
    role: str
    common_centroid: bool = False
    reverse_terminals: bool = False


@lru_cache(maxsize=4096)
def _complementary(a, b):
    # Differential ports and internal P/M branches in the flat imports.
    return ({a, b} in ({"VIN1", "VIN2"}, {"VOUT1", "VOUT2"}, {"P", "M"})
            or a != b and re.sub(r"P(?=\d*$)", "M", a) == re.sub(r"P(?=\d*$)", "M", b))


@lru_cache
def _rf_reflection(topology):
    """Find the differential branch exchange through the complete RF schematic.

    Removing transformers for fabrication disconnects the amplifier stages.
    Refine device and net classes with the external network still present, then
    check the proposed exchange against every terminal, including winding dots.
    """
    data = graph(topology)
    ports = {p: p for p in data["ports"]}
    ports.update(ip="input", im="input", op="output", om="output")
    if data["class"] == "transmitter":
        ports.update(a="tank", b="tank")

    edges, colors = defaultdict(list), {}

    def connect(a, b, pin):
        edges[a].append((pin, b))
        edges[b].append((pin, a))

    for name, part in data["instances"].items():
        device = ("device", name)
        if "model" in part:
            colors[device] = (part["model"], part["size"], part.get("multiplicity", 1))
        else:
            colors[device] = (name[0], *part["definition"].split()[3:])
        for pin, net in part["terminals"].items():
            node = ("net", net)
            colors[node] = ("net", ports.get(net, "internal"))
            connect(device, node, "end" if colors[device][0] in ("R", "C") else pin)
        for index, winding in enumerate(part.get("windings", ())):
            connect(device, ("device", winding), f"winding{index}")

    while True:
        classes = {}
        refined = {}
        for node, color in colors.items():
            signature = color, tuple(sorted((pin, colors[n]) for pin, n in edges[node]))
            refined[node] = classes.setdefault(signature, len(classes))
        if refined == colors:
            break
        colors = refined
    groups = defaultdict(list)
    for node, color in colors.items():
        groups[color].append(node)
    if any(len(group) > 2 for group in groups.values()):
        return {}
    swap = {a: b for group in groups.values() for a, b in zip(group, reversed(group))}
    for a, b in swap.items():
        if sorted((pin, swap[n]) for pin, n in edges[a]) != sorted(edges[b]):
            return {}
    return {net_name(n): net_name(swap[k, n][1]) for k, n in swap if k == "net"}


def match_block(circuit, *, common_centroid=True):
    """Retain local pairs, then match remaining RF branches across off-chip windings."""
    pairs = match(circuit.mos, circuit.passives, common_centroid=common_centroid)
    if circuit.category not in ("pa", "receiver", "transmitter"):
        return pairs
    swap = _rf_reflection(circuit.topology)
    used = {name for p in pairs for name in (p.left, p.right)}
    extra = []
    for a, b in combinations(circuit.mos, 2):
        if a.name in used or b.name in used:
            continue
        if ((a.kind, a.b, a.width, a.fingers) == (b.kind, b.b, b.width, b.fingers)
                and (swap.get(a.d), swap.get(a.g), swap.get(a.s)) == (b.d, b.g, b.s)
                and (a.d, a.g, a.s) != (b.d, b.g, b.s)):
            extra.append(Pair(a.name, b.name, "matched_branch"))
            used.update((a.name, b.name))
    for a, b in combinations(circuit.passives, 2):
        if a.name in used or b.name in used or (a.kind, a.value) != (b.kind, b.value):
            continue
        opposite = swap.get(a.a), swap.get(a.b)
        if opposite in ((b.a, b.b), (b.b, b.a)) and set(opposite) != {a.a, a.b}:
            extra.append(Pair(a.name, b.name, "passive", reverse_terminals=opposite == (b.b, b.a)))
            used.update((a.name, b.name))
    return pairs + tuple(extra)


def match(devices, passives, *, common_centroid=True):
    """Match one circuit or repeated slice. Only identical devices may be reflected.

    Establish branch correspondences at the inputs and regenerative nodes,
    then follow them through loads and stacked devices. Never guess between
    multiple outputs of a bias mirror on the basis of width alone.
    """
    groups = defaultdict(list)
    for m in devices:
        groups[m.kind, m.b, m.width, m.fingers].append(m)
    candidates = [pair for group in groups.values() for pair in combinations(group, 2)]
    sources = Counter((m.kind, m.s) for m in devices)
    bias = {(m.kind, m.b, m.g, m.s) for m in devices if m.d == m.g}
    outputs = Counter((m.kind, m.b, m.g, m.s) for m in devices if m.d != m.g)
    legs = defaultdict(set)
    for p in passives:
        if p.kind == "R":
            for a, b in ((p.a, p.b), (p.b, p.a)):
                if b not in ("VSS", "VDD"):
                    legs[a].add((b, p.value))

    pairs, used, branches = [], set(), {}

    def related(a, b):
        return branches.get(a) == b or _complementary(a, b)

    def add(a, b, role):
        if a.name in used or b.name in used:
            return
        if role != "passive":
            for x, y in ((a.d, b.d), (a.s, b.s), (a.g, b.g)):
                if x != y and x not in branches and y not in branches and not {"VDD", "VSS"} & {x, y}:
                    branches[x], branches[y] = y, x
        # A shared switch output can also look like a tail. Only split
        # complementary inputs, with at least two fingers per half.
        centroid = (common_centroid and role == "differential" and _complementary(a.g, b.g)
                    and a.fingers >= 4 and a.fingers % 2 == 0)
        pairs.append(Pair(a.name, b.name, role, centroid))
        used.update((a.name, b.name))

    for a, b in candidates:
        if a.d != b.d and (a.d, b.d) == (b.g, a.g):
            add(a, b, "cross_coupled")
    for a, b in candidates:
        if a.d == b.d or a.g == b.g:
            continue
        tail = a.s == b.s and a.s not in ("VDD", "VSS", a.b) and sources[a.kind, a.s] == 2
        degenerated = a.s != b.s and legs[a.s] & legs[b.s]
        if tail or degenerated or _complementary(a.g, b.g):
            add(a, b, "differential")
    for a, b in candidates:
        key = a.kind, a.b, a.g, a.s
        if ((a.g, a.s) == (b.g, b.s) and a.d != b.d and key in bias
                and outputs[key] == 2 and a.g not in (a.d, b.d)):
            add(a, b, "mirror_outputs")
    while True:
        before = len(pairs)
        for a, b in candidates:
            if a.name in used or b.name in used:
                continue
            if a.g == b.g and a.d != b.d:
                if related(a.d, b.d) or related(a.s, b.s):
                    mirror = a.s == b.s and a.g in (a.d, b.d)
                    add(a, b, "mirror" if mirror else "matched_load")
            elif related(a.g, b.g) and (a.s == b.s or related(a.s, b.s) or related(a.d, b.d)):
                add(a, b, "matched_branch")
        if len(pairs) == before:
            break
    for a, b in candidates:
        if (a.g, a.s) == (b.g, b.s) and a.d != b.d and outputs[a.kind, a.b, a.g, a.s] == 1 and a.g in (a.d, b.d):
            add(a, b, "mirror")

    for a, b in combinations(passives, 2):
        if (a.kind, a.value) != (b.kind, b.value):
            continue
        if (related(a.a, b.a) and (a.b == b.b or related(a.b, b.b))
                or related(a.b, b.b) and a.a == b.a):
            add(a, b, "passive")
    return tuple(pairs)
