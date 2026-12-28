"""Write the LVS reference from the original dut.sp.

Read connectivity and device sizes from the template independently of the graph
reader. Both paths share naming, scope and expression evaluation.
"""

from functools import lru_cache
import re

from anakim_layout.circuit import ANAKIM, evaluate, graphs, left_out_reason, net_name, pending_templates


def _subcircuits(text: str) -> dict:
    out, current = {}, None
    for line in text.splitlines():
        words = line.split()
        if not words or words[0].startswith("*"):
            continue
        if words[0].lower() == ".subckt":
            current = out[words[1]] = {"ports": words[2:], "lines": []}
        elif words[0].lower() == ".ends":
            current = None
        elif current is not None and not words[0].startswith("."):
            current["lines"].append(line.strip())
    return out


def _flatten(subs: dict, name: str, nets: dict, prefix: str):
    """Yield (flat instance name, words, net resolver) for every leaf element."""
    def resolve(net):
        return nets.get(net, prefix + net)
    for line in subs[name]["lines"]:
        words = line.split()
        if words[0][0] in "Xx":
            child = subs[words[-1]]
            yield from _flatten(subs, words[-1], dict(zip(child["ports"], map(resolve, words[1:-1]), strict=True)),
                                f"{prefix}{words[0]}.")
        else:
            yield prefix + words[0].replace("${prefix}", ""), words, resolve


def source_network(topology: str):
    """Return the original port order and all leaves including external components."""
    category = graphs()[topology]["class"] if topology in graphs() else pending_templates()[topology]
    subs = _subcircuits((ANAKIM / "circuits" / category / topology / "dut.sp").read_text())
    ports = {p: p for p in subs[topology]["ports"]}
    return list(ports), _flatten(subs, topology, ports, "")


def terminal_count(words):
    """Number of node arguments on an omitted SPICE element."""
    kind = words[0][0].upper()
    if kind == "K":
        return 0  # SPICE names two inductor instances here. Their L rows supply the nets.
    if kind == "Q":
        return 3
    if kind in "EG" and not words[3].lower().startswith(("vol=", "cur=")):
        return 4  # Linear controlled sources have two explicit sense nodes.
    return 2


@lru_cache
def _boundary(topology):
    """Find the physical interface independently of graph ports and control_nets."""
    ports, leaves = source_network(topology)
    outside = {net_name(n) for n in ports} | {"VDD", "VSS"}
    drawn, omitted = set(), {}
    for name, words, resolve in leaves:
        mos = words[0].startswith("${prefix}")
        reason = None if mos else left_out_reason(topology, name)
        if reason:
            omitted[name] = reason
            end = 1 + terminal_count(words)
            outside.update(net_name(resolve(n)) for n in words[1:end])
            for pair in re.findall(r"\bv\(([^)]+)\)", " ".join(words[end:]), re.I):
                outside.update(net_name(resolve(n.strip())) for n in pair.split(","))
        else:
            drawn.update(net_name(resolve(n)) for n in words[1:5 if mos else 3])
    return sorted(drawn & outside), omitted


def elements(topology: str, sizes: dict):
    """Yield ('M', name, d, g, s, b, kind, width, count) and ('R' or 'C', name, a, b, value) for drawn devices."""
    _, leaves = source_network(topology)
    for name, words, resolve in leaves:
        if words[0].startswith("${prefix}"):
            size = words[6].strip("${}")
            count = next((int(w[2:]) for w in words[7:] if w.upper().startswith("M=")), 1)
            count *= int(sizes.get("m" + size, 1))  # The OTA tables carry one multiplier per size.
            yield ("M", name, *(net_name(resolve(n)) for n in words[1:5]), words[5].strip("${}"), int(sizes[size]), count)
        elif not left_out_reason(topology, name):
            value = evaluate(" ".join(words[3:]), sizes)
            yield (words[0][0].upper(), name, net_name(resolve(words[1])), net_name(resolve(words[2])), value)


def spice(topology: str, sizes: dict, ports: list, length_um: float, *, fin_pitch_nm=None) -> str:
    """Emit per-finger sizes. KLayout's MOS4 W is the drawn channel height for a FinFET."""
    lines = [f".SUBCKT {topology.upper()} {' '.join(ports)}"]
    for e in elements(topology, sizes):
        name = e[1].replace(".", "_").upper()
        if e[0] == "M":
            _, _, d, g, s, b, kind, width, count = e
            nfin = f" NFIN={width}" if fin_pitch_nm else ""
            height = width * (fin_pitch_nm or 1)
            lines.append(f"M{name} {d} {g} {s} {b} {kind.upper()} L={length_um}U W={height / 1000:.4f}U{nfin} M={count}")
        else:
            lines.append(f"{e[0]}{name} {e[2]} {e[3]} {e[4]:.8g} {'RES' if e[0] == 'R' else 'CAP'}")
    return "\n".join([*lines, f".ENDS {topology.upper()}", ""])


def check_instances(circuit) -> None:
    """Compare unmerged leaves and the block interface before writing an LVS reference."""
    actual = [("M", m.name, m.d, m.g, m.s, m.b, m.kind, m.width, m.fingers) for m in circuit.mos]
    actual.extend((p.kind, p.name, p.a, p.b, p.value) for p in circuit.passives)
    expected = [(kind, name.replace(".", "_").upper(), *data)
                for kind, name, *data in elements(circuit.topology, circuit.sizes)]
    if sorted(actual) != sorted(expected):
        raise ValueError(f"{circuit.topology}: graphs.json and dut.sp disagree on physical devices")
    ports, omitted = _boundary(circuit.topology)
    if circuit.ports != ports or circuit.left_out != omitted:
        raise ValueError(f"{circuit.topology}: graphs.json and dut.sp disagree on the physical interface "
                         f"(expected ports {ports}, got {circuit.ports})")
