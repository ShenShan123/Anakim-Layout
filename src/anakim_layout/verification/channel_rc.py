"""Estimate distributed M2/M3 channel RC for technologies without full-block PEX.

Probe local terminals in a second KLayout extraction with the top-level routing
removed. Reconnect them through the verified channel, and check that collapsing
the inserted resistors recovers the original circuit. Intra-cell metal is ideal.
"""

from collections import defaultdict
from hashlib import sha256
from itertools import pairwise

from anakim_layout import plans
from anakim_layout.tech import TECHS, ICS55_LAYOUT_SCALE
from . import channel as masks, extraction, rcnet, spice


def segment(pdk, layer, width_nm, length_nm, cuts=0):
    """Return ohms and farads. Dimensions include drawn metal, before process scaling."""
    if layer not in (2, 3) or width_nm <= 0 or length_nm < 0 or cuts < 0:
        raise ValueError("invalid channel segment")
    length, width = length_nm / 1000, width_nm / 1000
    if pdk == "asap7":
        # OpenROAD ASAP7 setRC.tcl, default-width kOhm/um, fF/um and kOhm/via.
        r, c = (46.2311, .184542) if layer == 2 else (36.3251, .153955)
        return r * length * .018 / width + 17.2 * cuts, c * length * 1e-15
    if pdk == "freepdk45":
        # NangateOpenCellLibrary.tech.lef, RPERSQ, CPERSQDIST, EDGECAPACITANCE.
        sheet, via = .25, 5
        area, edge = (4.0896e-5 if layer == 2 else 2.7745e-5), 2.5157e-5
    elif pdk == "icsprout55":
        # N551P6M_ecos.lef for the metal and typical ICT for VIA2.
        sheet, via = .0914, 2
        area, edge = .0011069, (.0000391 if layer == 2 else .0000409)
        length, width = length * ICS55_LAYOUT_SCALE, width * ICS55_LAYOUT_SCALE
    else:
        raise ValueError(f"no channel model for {pdk}")
    return sheet * length / width + via * cuts, (width * area + 2 * edge) * length * 1e-12


def extract(c, cfg, gds, record):
    import klayout.db as db

    tech = TECHS[c.pdk]
    path = gds.parent / record["plan"]
    saved = plans.read(path)
    if (sha256(path.read_bytes()).hexdigest() != record["plan_sha256"]
            or saved["gds_sha256"] != record["gds_sha256"]):
        raise ValueError("unverified routing plan")
    selected = plans.restore(c, tech, saved, saved["inputs"])
    channel = selected.channel
    if channel.detail:
        raise ValueError("channel estimate requires straight trunks and risers")
    masks.check(gds, tech, selected)
    extraction.checked_network(tech, gds, c)
    local = extraction._extract(tech, gds, remove_channel=True)
    top, = local.netlist().each_circuit()
    mos, edges, caps = extraction.devices(tech, top)
    wires, loads = [], defaultdict(float)

    def connect(a, b, layer, width, length, cuts=0):
        r, cap = segment(c.pdk, layer, width, length, cuts)
        if a != b:
            if r <= 0:
                raise ValueError("empty resistive segment")
            wires.append((a, b, r))
        loads[a] += cap / 2
        loads[b] += cap / 2

    # Include the direct tap landings where a trunk overlaps a guard ring.
    ends = defaultdict(list)
    for i, row in enumerate(selected.rows):
        for net, x, py, via in row.pins:
            y = channel.height - py if i else py
            layer = local.layer_by_name("met2" if via else "met3")
            node = local.probe_net(layer, db.Point(x, y))
            if node is None:
                raise ValueError(f"missing {net} landing at {(x, y)}")
            riser = (i, x, py, via) in channel.pins[net]
            ends[net].append((x, y, via, node.name or node.cluster_id, riser))

    length = 0
    for index, (net, (left, right, y, width)) in enumerate(channel.trunks.items()):
        # A tap joined directly to a rail needs no vertical interconnect.
        points = {x: node for x, _, _, node, riser in ends[net] if not riser}
        if net in channel.labels:
            points[channel.labels[net][0]] = net
        for x, py, via, node, riser in ends[net]:
            if riser:
                junction = points.setdefault(x, f"track_{index}_{x}")
                connect(junction, node, 3, tech.riser, abs(py - y), 1 + int(via))
                length += abs(py - y)
        xs = sorted(points)
        if not xs or xs[0] < left or xs[-1] > right:
            raise ValueError(f"invalid trunk for {net}")
        for a, b in pairwise(xs):
            connect(points[a], points[b], 2, width, b - a)
        # Metal beyond the outermost contacts contributes capacitance only.
        for x, end in ((xs[0], left), (xs[-1], right)):
            loads[points[x]] += segment(c.pdk, 2, width, abs(x - end))[1]
        length += right - left
    if length != channel.length or not wires:
        raise ValueError("channel length mismatch or missing RC")

    root = rcnet._components([(a, b) for a, b, _ in wires], set(c.ports))
    plates = defaultdict(float)
    for (a, b), value in caps.items():
        plates[frozenset((root(a), root(b)))] += value
    mapping = extraction.check_network(c, [(k, w, root(g), root(b), root(s), root(d))
                                            for k, w, g, b, s, d in mos],
                                       [(root(a), root(b), r) for a, b, r in edges], plates)

    def name(n):
        return f"local_{n}" if isinstance(n, int) else n

    lines = [spice._mos(c, cfg, i, name(d), name(g), name(s), name(b), k, w)
             for i, (k, w, g, b, s, d) in enumerate(mos)]
    lines += [f"Rstrip{i} {name(a)} {name(b)} {r}" for i, (a, b, r) in enumerate(edges)]
    lines += [f"Cunit{i} {name(a)} {name(b)} {cap}" for i, ((a, b), cap) in enumerate(caps.items())]
    lines += [f"Rwire{i} {name(a)} {name(b)} {r}" for i, (a, b, r) in enumerate(wires)]
    ground = [(node, cap) for node, cap in loads.items() if node != "VSS" and cap > 0]
    lines += [f"Cwire{i} {name(node)} VSS {cap}" for i, (node, cap) in enumerate(ground)]
    stats = dict(fingers=len(mos), strips=len(edges), wire_r=len(wires), wire_c=len(ground),
                 routing_length_nm=length, channel_cap_f=sum(v for _, v in ground))
    return spice._core(c, "channel_rc", lines), {v: name(k) for k, v in mapping.items()}, stats
