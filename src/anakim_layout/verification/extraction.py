"""In-process KLayout extraction for the large LDO and op-amp parameter grids.

Compare the original finger networks before any parallel MOS reduction. These
families use series-folded resistors and parallel capacitor units, with no
series resistor pairs through otherwise unused internal nodes.
"""

from collections import Counter, defaultdict

from .parameters import fast_lvs_supported


def _extract(tech, path, *, remove_channel=False):
    """Use the same physical layers as anakim.lvs in a fresh flat extraction."""
    import klayout.db as db

    layout = db.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    if remove_channel:
        # Retain every instance and its local conductors. The top cell
        # contains only the routing channel and external port labels.
        for layer in layout.layer_indices():
            top.shapes(layer).clear()
    top.flatten(True)
    isolated = tech.name == "icsprout55" and layout.find_layer(*tech.layers["dnwell"]) is not None
    if tech.fin_pitch or isolated:
        # Create the extent in the same layout so the substrate subtraction
        # stays in KLayout's hierarchical region store.
        extent = layout.layer(db.LayerInfo("substrate_extent"))
        top.shapes(extent).insert(top.bbox())
    l2n = db.LayoutToNetlist(db.RecursiveShapeIterator(layout, top, []))
    layers = dict(tech.layers, marker=tech.marker)

    def mask(name):
        return l2n.make_polygon_layer(layout.layer(*layers[name]), name)

    well, diff, poly, nplus, pplus = map(mask, ("nwell", "diff", "poly", "nplus", "pplus"))
    if tech.fin_pitch:
        poly = poly - mask("gcut")
    else:
        polyres = mask("polyres")
    contact = mask("contact")
    m1, m2, m3, m4, m5 = (mask(f"met{i}") for i in range(1, 6))
    v1, v2, v3, v4 = (mask(f"via{i}") for i in range(1, 5))
    marker = mask("marker")
    cap = mask("mimtop") if tech.mim else None
    gate, sd = diff & poly, diff - poly
    if tech.name == "sky130":
        tap = mask("tap")
        hi = poly & polyres & mask("rpm")
        lo = m1 & mask("met1res")
        poly, m1 = poly - hi, m1 - lo
        low_terminal = m1
    elif tech.name in ("gf180mcu", "icsprout55"):
        tap = sd
        sab = mask("sab")
        hi, lo = poly & polyres & sab, (poly & polyres) - sab
        poly = poly - hi - lo
        low_terminal = poly
    elif tech.name == "freepdk45":
        tap = sd
        gate = gate & mask("vtg")
        hi = poly & polyres
        poly = poly - hi
        lo = low_terminal = None
    elif tech.fin_pitch:
        tap = sd
        hi = m1 & mask("met1res")
        m1 = m1 - hi
        lo = low_terminal = None
        crossings = gate & mask("fin")
        inset = (tech.fin_pitch - tech.mos.fin_width) // 2
        if (not (gate ^ crossings.sized(0, inset, 2)).is_empty()
                or any(p.bbox().height() != tech.mos.fin_width for p in crossings.each())):
            raise ValueError("fin geometry differs from active channels")
    else:
        raise ValueError(tech.name)

    if tech.fin_pitch or "pwell" in layers:
        bulk = l2n.make_polygon_layer(extent, "extent") - well if tech.fin_pitch else mask("pwell")
        l2n.connect(bulk)
        ngate, nsd, ptap = (region & bulk for region in (gate & nplus, sd & nplus, tap & pplus))
    else:
        if isolated:
            # Keep each tapped opening in NW1 separate from the substrate.
            dnwell = mask("dnwell")
            bulk = (l2n.make_polygon_layer(extent, "extent") - dnwell) | (dnwell - well)
            l2n.connect(bulk)
        else:
            bulk = db.Region()
            l2n.register(bulk, "BULK")
        ngate, nsd, ptap = (region - well for region in (gate & nplus, sd & nplus, tap & pplus))
    psd, ntap = sd & pplus & well, tap & nplus & well
    for kind, active, gates, body in (("NMOS", nsd, ngate, bulk),
                                      ("PMOS", psd, gate & pplus & well, well)):
        l2n.extract_devices(db.DeviceExtractorMOS4Transistor(kind),
                            dict(SD=active, G=gates, W=body, tS=active, tD=active, tG=poly, tW=body))
    for kind, body, wire in (("RHI", hi, m1 if tech.fin_pitch else poly), ("RLO", lo, low_terminal)):
        if body is not None:
            l2n.extract_devices(db.DeviceExtractorResistor(kind, 1), dict(R=body, C=wire, tA=wire, tB=wire))
    if cap is not None:
        l2n.extract_devices(db.DeviceExtractorCapacitor("CMIM", 1), dict(P1=m4 & cap, P2=cap, tA=m4, tB=cap))
    l2n.extract_devices(db.DeviceExtractorCapacitor("CPLT", 1), dict(P1=m2 & marker, P2=m3 & marker, tA=m2, tB=m3))

    if tech.fin_pitch:
        sdt, lisd, lig = map(mask, ("sdt", "lisd", "lig"))
        for layer in (sdt, lisd, lig):
            l2n.connect(layer)
        for a, b in ((sdt, lisd), (lig, lisd), (lig, contact), (lisd, contact)):
            l2n.connect(a, b)
    else:
        sdt = lig = contact
    for layer in (nsd, psd, ptap, ntap):
        l2n.connect(layer)
        l2n.connect(layer, sdt)
    l2n.connect(poly)
    l2n.connect(poly, lig)
    chain = [contact, m1, v1, m2, v2, m3, v3, m4, v4 - cap if cap is not None else v4, m5]
    for layer in chain + [well]:
        l2n.connect(layer)
    for a, b in zip(chain, chain[1:]):
        l2n.connect(a, b)
    if cap is not None:
        cap_via = v4 & cap
        l2n.connect(cap)
        l2n.connect(cap_via)
        l2n.connect(cap, cap_via)
        l2n.connect(cap_via, m5)
    l2n.connect(well, ntap)
    l2n.connect(bulk, ptap)
    if not tech.fin_pitch and "pwell" not in layers and not isolated:
        l2n.connect_global(bulk, "SUBSTRATE")
        l2n.connect_global(ptap, "SUBSTRATE")
    l2n.connect(m2, l2n.make_text_layer(layout.layer(*layers["label"]), "labels"))
    l2n.extract_netlist()
    if list(l2n.each_error()):
        raise ValueError("KLayout reported extraction errors")
    return l2n


def _resistors(edges, used):
    """Walk resistor chains once, joining only unused junctions of degree two."""
    links = defaultdict(list)
    for i, (a, b, _) in enumerate(edges):
        if a == b:
            raise ValueError("shorted resistor")
        links[a].append((i, b))
        links[b].append((i, a))
    ends = {n for n, incident in links.items() if n in used or len(incident) != 2}
    parts, seen = [], set()
    for a, incident in links.items():
        if a not in ends:
            continue
        for i, b in incident:
            if i in seen:
                continue
            value = 0.0
            while True:
                seen.add(i)
                value += edges[i][2]
                if b in ends:
                    break
                left, right = links[b]
                i, b = right if left[0] == i else left
            if a == b:
                raise ValueError("shorted resistor chain")
            parts.append(("R", a, b, value))
    if len(seen) != len(edges):
        raise ValueError("isolated resistor loop")
    return parts


def _colors(devices, parts, colors, palette):
    """Refine each net by the terminal roles and current colors of its neighbors."""
    links = defaultdict(list)
    for kind, width, g, b, s, d in devices:
        signature = (kind, width, colors[g], colors[b], *sorted((colors[s], colors[d])))
        for role, node in zip("GBXX", (g, b, s, d)):
            links[node].append((role, *signature))
    for kind, a, b, _ in parts:
        links[a].append((kind, colors[b]))
        links[b].append((kind, colors[a]))
    out = {}
    for n, neighbors in links.items():
        key = (colors[n], tuple(sorted(neighbors)))
        out[n] = palette.setdefault(key, len(palette))
    return out


def _match_nets(mos, passive, expected, target, ports):
    """Find one bijection, checking all devices under that same net assignment."""
    want_mos = Counter((k, w, g, b, frozenset((s, d))) for k, w, g, b, s, d in expected)
    want_parts = sorted((k, min(a, b), max(a, b), v) for k, a, b, v in target)

    def check(ids):
        got = Counter((k, w, ids[g], ids[b], frozenset((ids[s], ids[d]))) for k, w, g, b, s, d in mos)
        if got != want_mos:
            return False
        parts = sorted((k, min(ids[a], ids[b]), max(ids[a], ids[b]), v) for k, a, b, v in passive)
        return len(parts) == len(want_parts) and all(x[:3] == y[:3] and abs(x[3] / y[3] - 1) <= .01
                                                    for x, y in zip(parts, want_parts))

    def match(left, right):
        # Repeated arrays can have hundreds of identical local signatures.
        # Propagate differences from fixed ports before resolving any symmetry.
        while True:
            count = len(set(left.values()))
            palette = {}
            left = _colors(mos, passive, left, palette)
            right = _colors(expected, target, right, palette)
            if Counter(left.values()) != Counter(right.values()):
                return None
            if len(palette) == count:
                break
        actual, wanted = defaultdict(list), defaultdict(list)
        for n, color in left.items():
            actual[color].append(n)
        for n, color in right.items():
            wanted[color].append(n)
        ids = {a: b for k in actual for a, b in zip(actual[k], wanted[k])}
        if check(ids):
            return ids
        groups = [k for k in actual if len(actual[k]) > 1]
        if groups:
            k = min(groups, key=lambda i: len(actual[i]))
            left[actual[k][0]] = len(palette)
            for candidate in wanted[k]:
                found = match(left.copy(), {**right, candidate: len(palette)})
                if found is not None:
                    return found
        return None

    pins = {name: i for i, name in enumerate(sorted(ports), 1)}
    return match(defaultdict(int, pins), defaultdict(int, pins))


def check_masks(tech, path, circuit):
    """Check a GDS against an instance list already cross-checked with dut.sp."""
    if not fast_lvs_supported(circuit.topology):
        raise ValueError("use the packaged LVS deck for this family")
    checked_network(tech, path, circuit)


def checked_network(tech, path, circuit, *, net_map=None):
    """Extract and validate individual fingers and nominal passives before reduction."""
    extraction = _extract(tech, path)
    top, = extraction.netlist().each_circuit()
    ports = set(circuit.ports)
    if top.name != circuit.topology.upper() or {n.name for n in top.each_net() if n.name} != ports:
        raise ValueError("wrong layout top cell or port names")
    mos, edges, caps = devices(tech, top)
    mapping = check_network(circuit, mos, edges, caps)
    if net_map is not None:
        net_map.update(mapping)
    return mos, edges, caps


def devices(tech, top):
    """Read individual device terminals, preserving local KLayout cluster IDs."""

    def terminal(device, pin):
        net = device.net_for_terminal(pin)
        return net.name or net.cluster_id

    mos, edges = [], []
    caps = defaultdict(float)
    for device in top.each_device():
        kind = device.device_class().name
        param = device.parameter
        if kind in ("NMOS", "PMOS"):
            pins = [terminal(device, p) for p in "GBSD"]
            if round(1000 * param("L")) != tech.length:
                raise ValueError("wrong channel length")
            size, remainder = divmod(round(1000 * param("W")), tech.fin_pitch or 1)
            if remainder:
                raise ValueError("fractional fin count")
            mos.append((kind.lower(), size, *pins))
        elif kind in ("RHI", "RLO"):
            style = next(x for x in tech.resistors if x.name == kind)
            ends, slope = style.widths[round(1000 * param("W"))]
            edges.append((terminal(device, "A"), terminal(device, "B"), ends + slope * param("L")))
        elif kind in ("CPLT", "CMIM"):
            coeff = tech.mim if kind == "CMIM" else tech.plate
            pair = frozenset(terminal(device, p) for p in "AB")
            caps[pair] += coeff["area"] * param("A") + coeff["edge"] * param("P")
        else:
            raise ValueError(f"unknown device class {kind}")
    return mos, edges, caps


def check_network(circuit, mos, edges, caps):
    """Verify the physical network after collapsing only interconnect parasitics."""
    ports = set(circuit.ports)
    used = ports.union(*caps)
    for _, _, gate, body, source, drain in mos:
        used.update((gate, body, source, drain))
    passive = _resistors(edges, used)
    for (a, b), value in caps.items():
        passive.append(("C", a, b, value))
    expected = [(m.kind, m.width, m.g, m.b, m.s, m.d) for m in circuit.mos for _ in range(m.fingers)]
    # A ladder can have unobserved series junctions in the source as well.
    target = [("C", p.a, p.b, p.value) for p in circuit.passives if p.kind == "C"]
    fixed = {n for m in circuit.mos for n in (m.g, m.b, m.s, m.d)} | ports
    fixed.update(n for _, a, b, _ in target for n in (a, b))
    target += _resistors([(p.a, p.b, p.value) for p in circuit.passives if p.kind == "R"], fixed)
    mapping = _match_nets(mos, passive, expected, target, ports)
    if mapping is None:
        raise ValueError("extracted device networks differ")
    return mapping
