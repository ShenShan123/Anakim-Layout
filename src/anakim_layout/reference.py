"""Write the LVS reference from the original dut.sp.

Read connectivity and device sizes from the template independently of the graph
reader. Both paths share naming, scope and expression evaluation.
"""

from anakim_layout.circuit import ANAKIM, evaluate, graphs, left_out_reason, net_name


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


def elements(topology: str, sizes: dict):
    """Yield ('M', name, d, g, s, b, kind, width, count) and ('R' or 'C', name, a, b, value) for drawn devices."""
    category = graphs()[topology]["class"]
    subs = _subcircuits((ANAKIM / "circuits" / category / topology / "dut.sp").read_text())
    ports = {p: p for p in subs[topology]["ports"]}
    for name, words, resolve in _flatten(subs, topology, ports, ""):
        if left_out_reason(topology, name):
            continue
        if words[0].startswith("${prefix}"):
            size = words[6].strip("${}")
            count = next((int(w[2:]) for w in words[7:] if w.upper().startswith("M=")), 1)
            count *= int(sizes.get("m" + size, 1))  # The OTA tables carry one multiplier per size.
            yield ("M", name, *(net_name(resolve(n)) for n in words[1:5]), words[5].strip("${}"), int(sizes[size]), count)
        else:
            value = evaluate(" ".join(words[3:]), sizes)
            yield (words[0][0].upper(), name, net_name(resolve(words[1])), net_name(resolve(words[2])), value)


def spice(topology: str, sizes: dict, ports: list, length_um: float) -> str:
    lines = [f".SUBCKT {topology.upper()} {' '.join(ports)}"]
    for e in elements(topology, sizes):
        name = e[1].replace(".", "_").upper()
        if e[0] == "M":
            _, _, d, g, s, b, kind, width, count = e
            lines.append(f"M{name} {d} {g} {s} {b} {kind.upper()} L={length_um}U W={width / 1000:.4f}U M={count}")
        else:
            lines.append(f"{e[0]}{name} {e[2]} {e[3]} {e[4]:.8g} {'RES' if e[0] == 'R' else 'CAP'}")
    return "\n".join([*lines, f".ENDS {topology.upper()}", ""])


def check_instances(circuit) -> None:
    """Compare individual, unmerged leaves before LVS can combine parallel devices."""
    actual = [("M", m.name, m.d, m.g, m.s, m.b, m.kind, m.width, m.fingers) for m in circuit.mos]
    actual.extend((p.kind, p.name, p.a, p.b, p.value) for p in circuit.passives)
    expected = [(kind, name.replace(".", "_").upper(), *data)
                for kind, name, *data in elements(circuit.topology, circuit.sizes)]
    if sorted(actual) != sorted(expected):
        raise ValueError(f"{circuit.topology}: graphs.json and dut.sp disagree on physical devices")
