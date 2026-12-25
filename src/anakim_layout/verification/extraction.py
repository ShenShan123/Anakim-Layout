"""In-process KLayout extraction for the large LDO and op-amp parameter grids.

Compare the original finger networks before any parallel MOS reduction. These
families use series-folded resistors and parallel capacitor units, with no
series resistor pairs through otherwise unused internal nodes.
"""

from collections import Counter, defaultdict
from itertools import permutations, product

import klayout.db as db


def _extract(tech, path):
    """Use the same physical layers as anakim.lvs in a fresh flat extraction."""
    layout = db.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    top.flatten(True)
    l2n = db.LayoutToNetlist(db.RecursiveShapeIterator(layout, top, []))
    layers = dict(tech.layers, marker=tech.marker)

    def mask(name):
        return l2n.make_polygon_layer(layout.layer(*layers[name]), name)

    well, diff, poly, polyres, nplus, pplus = map(mask, ("nwell", "diff", "poly", "polyres", "nplus", "pplus"))
    contact = mask("contact")
    m1, m2, m3, m4, m5 = (mask(f"met{i}") for i in range(1, 6))
    v1, v2, v3, v4 = (mask(f"via{i}") for i in range(1, 5))
    cap, marker = mask("mimtop"), mask("marker")
    gate, sd = diff & poly, diff - poly
    if tech.name == "sky130":
        tap = mask("tap")
        hi = poly & polyres & mask("rpm")
        lo = m1 & mask("met1res")
        poly, m1 = poly - hi, m1 - lo
        low_terminal = m1
    elif tech.name == "gf180mcu":
        tap = sd
        sab = mask("sab")
        hi, lo = poly & polyres & sab, (poly & polyres) - sab
        poly = poly - hi - lo
        low_terminal = poly
    else:
        raise ValueError(tech.name)

    bulk = db.Region()
    l2n.register(bulk, "BULK")
    nsd, psd = (sd & nplus) - well, sd & pplus & well
    ptap, ntap = (tap & pplus) - well, tap & nplus & well
    for kind, active, gates, body in (("NMOS", nsd, (gate & nplus) - well, bulk),
                                      ("PMOS", psd, gate & pplus & well, well)):
        l2n.extract_devices(db.DeviceExtractorMOS4Transistor(kind),
                            dict(SD=active, G=gates, W=body, tS=active, tD=active, tG=poly, tW=body))
    for kind, body, wire in (("RHI", hi, poly), ("RLO", lo, low_terminal)):
        l2n.extract_devices(db.DeviceExtractorResistor(kind, 1), dict(R=body, C=wire, tA=wire, tB=wire))
    for kind, a, b, bot, top in (("CMIM", m4 & cap, cap, m4, cap), ("CPLT", m2 & marker, m3 & marker, m2, m3)):
        l2n.extract_devices(db.DeviceExtractorCapacitor(kind, 1), dict(P1=a, P2=b, tA=bot, tB=top))

    for layer in (nsd, psd, ptap, ntap, poly):
        l2n.connect(layer)
        l2n.connect(layer, contact)
    cap_via = v4 & cap
    chain = [contact, m1, v1, m2, v2, m3, v3, m4, v4 - cap, m5]
    for layer in chain + [cap_via, cap, well]:
        l2n.connect(layer)
    for a, b in zip(chain, chain[1:]):
        l2n.connect(a, b)
    l2n.connect(cap, cap_via)
    l2n.connect(cap_via, m5)
    l2n.connect(well, ntap)
    l2n.connect(bulk, ptap)
    l2n.connect_global(bulk, "SUBSTRATE")
    l2n.connect_global(ptap, "SUBSTRATE")
    l2n.connect(m2, l2n.make_text_layer(layout.layer(*layers["label"]), "labels"))
    l2n.extract_netlist()
    if list(l2n.each_error()):
        raise ValueError("KLayout reported extraction errors")
    return l2n


def _resistors(edges, used):
    """Join adjacent folds only through unnamed resistor-only nodes of degree two."""
    while True:
        links = defaultdict(list)
        for i, (a, b, _) in enumerate(edges):
            if a == b:
                raise ValueError("shorted resistor")
            links[a].append((i, b))
            links[b].append((i, a))
        mid = next((x for x in links if x not in used and len(links[x]) == 2), None)
        if mid is None:
            return [("R", a, b, value) for a, b, value in edges]
        (i, a), (j, b) = links[mid]
        edges.append((a, b, edges.pop(j)[2] + edges.pop(i)[2]))


def _groups(devices, parts, ports):
    """Only nets with identical incident terminal types can be equivalent."""
    terminals = defaultdict(list)
    for kind, width, gate, body, source, drain in devices:
        for pin, n in zip("GBXX", (gate, body, source, drain)):
            terminals[n].append((kind, width, pin))
    for kind, a, b, _ in parts:
        for n in (a, b):
            terminals[n].append((kind,))
    groups = defaultdict(list)
    for net, pins in terminals.items():
        groups[net if net in ports else None, tuple(sorted(pins))].append(net)
    return groups


def _matches(mos, passive, expected, target, ports):
    actual = _groups(mos, passive, ports)
    wanted = _groups(expected, target, ports)
    if actual.keys() != wanted.keys() or any(len(v) != len(wanted[k]) for k, v in actual.items()):
        return False
    want_mos = Counter((k, w, g, b, frozenset((s, d))) for k, w, g, b, s, d in expected)
    want_parts = sorted((k, min(a, b), max(a, b), v) for k, a, b, v in target)
    names = [x for group in actual.values() for x in group]
    # Enumerate the remaining internal-net symmetries. Compare complete
    # devices under each single bijection, including parallel copies.
    for mapping in product(*(permutations(wanted[k]) for k in actual)):
        ids = dict(zip(names, (x for group in mapping for x in group), strict=True))
        got = Counter((k, w, ids[g], ids[b], frozenset((ids[s], ids[d]))) for k, w, g, b, s, d in mos)
        if want_mos != got:
            continue
        parts = sorted((k, min(ids[a], ids[b]), max(ids[a], ids[b]), v) for k, a, b, v in passive)
        if len(parts) == len(want_parts) and all(x[:3] == y[:3] and abs(x[3] / y[3] - 1) <= .01
                                                for x, y in zip(parts, want_parts)):
            return True
    return False


def check_masks(tech, path, circuit):
    """Check a GDS against an instance list already cross-checked with dut.sp."""
    if circuit.category not in ("ldo", "opamp"):
        raise ValueError("use the packaged LVS deck for this family")
    extraction = _extract(tech, path)
    top, = extraction.netlist().each_circuit()
    ports = set(circuit.ports)
    if top.name != circuit.topology.upper() or {n.name for n in top.each_net() if n.name} != ports:
        raise ValueError("wrong layout top cell or port names")

    def terminal(device, pin):
        net = device.net_for_terminal(pin)
        return net.name or net.cluster_id

    mos, edges = [], []
    caps = defaultdict(float)
    used = set(ports)
    for device in top.each_device():
        kind = device.device_class().name
        param = device.parameter
        if kind in ("NMOS", "PMOS"):
            pins = [terminal(device, p) for p in "GBSD"]
            used.update(pins)
            if round(1000 * param("L")) != tech.length:
                raise ValueError("wrong channel length")
            mos.append((kind.lower(), round(1000 * param("W")), *pins))
        elif kind in ("RHI", "RLO"):
            style = next(x for x in tech.resistors if x.name == kind)
            ends, slope = style.widths[round(1000 * param("W"))]
            edges.append((terminal(device, "A"), terminal(device, "B"), ends + slope * param("L")))
        elif kind in ("CPLT", "CMIM"):
            coeff = tech.mim if kind == "CMIM" else tech.plate
            pair = frozenset(terminal(device, p) for p in "AB")
            used.update(pair)
            caps[pair] += coeff["area"] * param("A") + coeff["edge"] * param("P")
        else:
            raise ValueError(f"unknown device class {kind}")
    passive = _resistors(edges, used)
    for (a, b), value in caps.items():
        passive.append(("C", a, b, value))
    expected = [(m.kind, m.width, m.g, m.b, m.s, m.d) for m in circuit.mos for _ in range(m.fingers)]
    target = [(p.kind, p.a, p.b, p.value) for p in circuit.passives]
    if not _matches(mos, passive, expected, target, ports):
        raise ValueError("extracted device networks differ")
