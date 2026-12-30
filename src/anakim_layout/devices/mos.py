"""Planar MOS and tap rings adapted from gLayout's fet, via_gen and guardring.

Copyright (c) 2024 OpenFASOC Team. See licenses/gLayout-MIT.txt.
The supported Anakim cells have one row of fingers, one shared row tap,
and gate, drain and source bars on met2. Generate their masks directly.
"""

from decimal import Decimal, ROUND_CEILING
from functools import lru_cache
import math

from anakim_layout.tech import Tech
from . import finfet
from .geometry import Cell, Pin, snap


def _array(center, length, pitch, enclosure=0, reserve=0):
    """Centred cut coordinates. Reserve one pitch at the ends of a tap or diffusion."""
    # Keep gLayout's micrometre floor operation at exact pitch boundaries.
    count = math.floor((length / 1000 - enclosure / 1000) / (pitch / 1000))
    count = max(1, count - reserve)
    start = center - (count - 1) * pitch // 2
    return range(start, start + count * pitch, pitch)


def _square(cell, tech, name, x, y, side):
    # A 65 nm cut spans an odd number of grid steps. Shift its centre by half
    # a step so both edges stay on grid and the cut keeps its full size.
    r = side // (2 * tech.grid) * tech.grid
    cell.rect(tech.layers[name], x - r, y - r, x - r + side, y - r + side)


def _stack(cell, tech, x, y, include_contact=True):
    """A via1 cut and its lower pad, with met2 supplied by the surrounding bar."""
    if include_contact:
        _square(cell, tech, "contact", x, y, tech.cut["contact"][0])
    _square(cell, tech, "via1", x, y, tech.cut["via1"][0])
    pad = max(tech.mos.via_bottom, tech.mos.contact_pad) if include_contact else tech.mos.via_bottom
    _square(cell, tech, "met1", x, y, pad)


def _bar_positions(tech, width):
    """Reproduce the two grid snaps of the original planar finger array.

    gLayout places the gate lead on a 2 nm grid in micrometres and centres
    the bounding box at 1 nm before export to the 5 nm manufacturing grid.
    A single rounding step can move an entire finger row by one grid unit.
    """
    r = tech.mos
    gate_edge = (width / 2 + r.poly_end) / 1000 + r.gate_space / 1000
    lead = (Decimal(str(gate_edge)) * 500).to_integral_value(rounding=ROUND_CEILING) * 2
    gate_height = max(r.contact_pad, r.via_top)
    bar, space = r.via_top / 1000, r.met2_space / 1000
    drain = (width + r.via_top) / 2000 + (2 * space + bar / 2 + bar)
    drain_edge = Decimal(str(drain + bar / 2)) * 1000
    gate_center = (int(lead) + gate_height // 2) / 1000
    gate_edge_nm = Decimal(str(gate_center + gate_height / 2000)) * 1000
    offset = round((drain_edge - gate_edge_nm) / 2)
    center = snap(offset, tech.grid)
    gate = snap(int(lead) + offset, tech.grid)
    source = center - width // 2 - r.met2_space - r.via_top
    return center, Pin(gate, gate + gate_height), source, source - r.via_top - r.met2_space


@lru_cache(maxsize=None)
def transistor(tech: Tech, kind: str, width: int, fingers: int, *, split=False) -> Cell:
    """One diffusion strip. A split strip shares a source between two equal groups."""
    r, layers = tech.mos, tech.layers
    if kind not in ("nmos", "pmos") or fingers < 1:
        raise ValueError(f"invalid transistor {kind} with {fingers} fingers")
    if split and (fingers < 4 or fingers % 2):
        raise ValueError("a split strip needs two equal groups of at least two fingers")
    if tech.fin_pitch:
        cell, gate, s, d = finfet.strip(tech, kind, width, fingers, split)
        return _bars(cell, tech, gate, s, d, fingers, split)
    if width < max(r.contact_pad, r.via_top) or width % (2 * tech.grid):
        raise ValueError(f"unsupported {tech.name} channel width {width} nm")
    contact = tech.cut["contact"][0]
    pitch = tech.length + max(r.contact_pad, contact + 2 * r.poly_gap)
    diff_width = fingers * pitch + max(r.contact_pad, r.via_top) + 2 * r.diff_enclosure
    slots = max(5 if split else 3, math.ceil((diff_width + 2 * r.implant + tech.cell_gap) / tech.slot))
    name = f"{kind}_w{width}_nf{fingers}"
    cell = Cell("AB_" + name if split else name, slots)
    cx = slots * tech.pitch
    cy, gate, source, drain = _bar_positions(tech, width)
    low, high = cy - width // 2, cy + width // 2
    left, right = cx - diff_width // 2, cx + diff_width // 2
    cell.rect(layers["diff"], left, low, right, high)
    e = r.implant
    # ICsprout55 requires the implant to enclose the field poly and its contact pad.
    implant_low, implant_high = (low - r.poly_end, gate.y1) if tech.name == "icsprout55" else (low, high)
    cell.rect(layers["nplus" if kind == "nmos" else "pplus"], left - e, implant_low - e,
              right + e, implant_high + e)

    # Contacts and vias on the diffusion are separate arrays with different pitches.
    contacts = _array(cy, width, sum(tech.cut["contact"]), reserve=1)
    via_pitch = max(r.via_bottom + r.met1_space, sum(tech.cut["via1"]))
    via_margin = r.via_top - tech.cut["via1"][0]
    vias = _array(cy, width, via_pitch, via_margin)
    first = cx - fingers * pitch // 2
    half = r.via_top // 2
    bottom = r.via_bottom // 2
    strap = r.contact_pad // 2
    source_parity = (fingers // 2) % 2 if split else 0
    for i in range(fingers + 1):
        x = first + i * pitch
        # Even with odd-sized groups, the diffusion at the split must be source.
        bar = source if i % 2 == source_parity else drain
        cell.rect(layers["met1"], x - strap, bar - bottom, x + strap, high)
        for y in contacts:
            _square(cell, tech, "contact", x, y, contact)
        for y in vias:
            _square(cell, tech, "via1", x, y, tech.cut["via1"][0])
        if bottom > strap:
            cell.rect(layers["met1"], x - bottom, vias[0] - bottom, x + bottom, vias[-1] + bottom)
        # A 200 nm square island falls below the ICsprout55 M2 area rule.
        extend = max(0, 260 - width) // 2 if tech.name == "icsprout55" else 0
        cell.rect(layers["met2"], x - half, low - extend, x + half, high + extend)
        _stack(cell, tech, x, bar, include_contact=False)
        if i < fingers:
            gate_x = x + pitch // 2
            cell.rect(layers["poly"], gate_x - tech.length // 2, low - r.poly_end,
                      gate_x + tech.length // 2, gate.y0)

    group = fingers // 2 if split else fingers
    gate_width = (group - 1) * pitch + tech.length
    if tech.name == "icsprout55":
        # Flare only the free end of a single gate for the 90 nm CT.
        gate_width = max(gate_width, r.contact_pad)
    centers = (cx - group * pitch // 2, cx + group * pitch // 2) if split else (cx,)
    for center in centers:
        cell.rect(layers["poly"], center - gate_width // 2, gate.y0, center + gate_width // 2, gate.y1)
        for x in _array(center, gate_width, max(r.contact_pad, r.via_bottom) + r.met1_space, via_margin):
            _stack(cell, tech, x, gate.y)
    s, d = Pin(source - half, source + half), Pin(drain - half, drain + half)
    return _bars(cell, tech, gate, s, d, fingers, split)


def _bars(cell, tech, gate, s, d, fingers, split):
    """Share the access pattern between planar and fin devices."""
    slots, cx = cell.slots, cell.slots * tech.pitch
    r, layers, group = tech.mos, tech.layers, fingers // 2
    edge = tech.pitch - tech.riser_end
    end = slots * tech.slot - edge
    if split:
        # Independent G and D bars. Offset gate risers toward the split
        # to minimize the difference between outer and inner spans.
        k = slots // 2
        # Distribute current over extra source and drain landings on wide strips.
        drains = (0, k - 2) if group > 4 and k >= 5 else (0,)
        if len(drains) > 1:
            sources = (k // 2, slots - 1 - k // 2)
        else:
            sources = (k,) if slots % 2 else (k - 2, k + 1)
        cell.pins["S"] = Pin(s.y0, s.y1, sources)
        cell.rect(layers["met2"], edge, s.y0, end, s.y1)
        gap = r.met2_space // 2
        for key, pin, cols in (("G", gate, (k - 1,)), ("D", d, drains)):
            cell.pins["A" + key] = Pin(pin.y0, pin.y1, cols)
            cell.pins["B" + key] = Pin(pin.y0, pin.y1, tuple(slots - 1 - col for col in cols))
            cell.rect(layers["met2"], edge, pin.y0, cx - gap, pin.y1)
            cell.rect(layers["met2"], cx + gap, pin.y0, end, pin.y1)
    else:
        cell.pins = {"G": gate, "S": s, "D": d}
        for pin in cell.pins.values():
            cell.rect(layers["met2"], edge, pin.y0, end, pin.y1)
    return cell


def _alternating_half(tech, kind, width, fingers):
    """Four isolated one-finger units. Reflection completes the ABBA and BAAB rows."""
    if fingers != 4 or tech.name not in ("sky130", "gf180mcu"):
        raise ValueError("alternating rows require four fingers on SKY130 or GF180MCU")
    unit = transistor(tech, kind, width, 1)
    # Each row needs three distinct access columns per unit. Extend only the
    # bars, keeping both source diffusions and the two row fanouts separate.
    columns = max(6, unit.slots)
    span = columns * tech.slot
    cell = Cell("ALT_" + unit.name, 2 * columns)
    _, bottom, _, top = unit.bounds()
    stride = top - bottom + tech.cell_gap
    x = (columns - unit.slots) * tech.pitch
    cell.arrays.append((unit, x, 0, 2, 2, span, stride))
    margin = tech.pitch - tech.riser_end
    for row, order in enumerate(("AB", "BA")):
        for side, owner in enumerate(order):
            for index, terminal in enumerate("SGD"):
                bar = unit.pins[terminal]
                y0, y1 = bar.y0 + row*stride, bar.y1 + row*stride
                col = side*columns + 2*index + row
                cell.rect(tech.layers["met2"], side*span + margin, y0, (side+1)*span - margin, y1)
                cell.pins[f"{owner}{row}{terminal}"] = Pin(y0, y1, (col,))
    return cell


@lru_cache(maxsize=None)
def centroid_half(tech, kind, width, fingers, shared_source, *, alternating=False):
    """The left AB strip is reflected to BA on the right of the pair axis."""
    if alternating:
        return _alternating_half(tech, kind, width, fingers)
    if fingers < 4 or fingers % 2:
        raise ValueError("a centroid pair needs two equal groups of at least two fingers")
    if shared_source:
        return transistor(tech, kind, width, fingers, split=True)
    # Degeneration needs separate diffusion and independent source straps.
    unit = transistor(tech, kind, width, fingers // 2)
    cell = Cell("AB_" + unit.name + "_iso", 2 * unit.slots)
    if tech.fin_pitch:
        cell.info = dict(nfin=width, fingers=fingers)
    cell.arrays.append((unit, 0, 0, 2, 1, unit.slots * tech.slot, 0))
    count = min((unit.slots - 1) // 2, (fingers + 7) // 8)
    cols = [round(i * (unit.slots - 2) / (2 * count - 1)) for i in range(2 * count)]
    for i, prefix in enumerate(("A", "B")):
        for key, columns in (("S", cols[::2]), ("D", cols[1::2]), ("G", [unit.slots - 1])):
            pin = unit.pins[key]
            landings = tuple(cell.slots - 1 - col if i else col for col in columns)
            cell.pins[prefix + key] = Pin(pin.y0, pin.y1, landings)
    return cell


@lru_cache(maxsize=256)
def guard_ring(tech: Tech, width: int, height: int, well: bool, *, deep=False) -> Cell:
    """Shared tap around an opening with lower left at (0, 0). Connect all four corners."""
    if tech.fin_pitch:
        return finfet.taps(tech, width, height, well, False)
    r, layers = tech.mos, tech.layers
    kind = "deep" if deep else "n" if well else "p"
    cell = Cell(f"ring_{kind}_{width}_{height}", 0)
    tap = r.tap_width
    for name, inset in (("tap", 0), ("nplus" if well or deep else "pplus", r.tap_implant)):
        outer = tap + inset
        layer = layers[name]
        for y in (-outer, height - inset):
            cell.rect(layer, -outer, y, width + outer, y + outer + inset)
        for x in (-outer, width - inset):
            cell.rect(layer, x, inset, x + outer + inset, height - inset)
    if well or "pwell" in layers:
        margin = tap + r.tap_implant + tech.well
        bounds = -margin, -margin, width + margin, height + margin
        cell.rect(layers["nwell" if well else "pwell"], *bounds)
        if "vtg" in layers:
            cell.rect(layers["vtg"], *bounds)

    vhalf = max(tap, r.contact_pad) // 2
    hhalf = max(tap, r.via_top, r.contact_pad) // 2
    ys = _array(height // 2, height, sum(tech.cut["contact"]), reserve=1)
    pad = max(r.contact_pad, r.via_bottom)
    xs = _array(width // 2, width, pad + r.met1_space, r.via_top - tech.cut["via1"][0], reserve=1)
    for x in (-tap // 2, width + tap // 2):
        cell.rect(layers["met1"], x - vhalf, -tap // 2 - hhalf, x + vhalf, height + tap // 2 + hhalf)
        for y in ys:
            _square(cell, tech, "contact", x, y, tech.cut["contact"][0])
    for side, y in (("S", -tap // 2), ("N", height + tap // 2)):
        cell.pins[side] = Pin(y - hhalf, y + hhalf)
        edge = tap // 2 + vhalf
        cell.rect(layers["met2"], -edge, y - hhalf, width + edge, y + hhalf)
        cell.rect(layers["met1"], xs[0] - pad // 2, y - pad // 2, xs[-1] + pad // 2, y + pad // 2)
        for x in xs:
            _square(cell, tech, "contact", x, y, tech.cut["contact"][0])
            _square(cell, tech, "via1", x, y, tech.cut["via1"][0])
        # Align each corner via stack to the outside of the vertical strap.
        for x in (-edge + hhalf, width + edge - hhalf):
            _stack(cell, tech, x, y, include_contact=False)
    return cell


@lru_cache(maxsize=256)
def isolated_ring(tech: Tech, width: int, height: int) -> Cell:
    """Local p-well tap, deep n-well tied to VDD, and surrounding substrate tap."""
    if tech.fin_pitch:
        return finfet.taps(tech, width, height, False, True)
    iso = tech.isolation
    cell = Cell(f"isolated_{width}_{height}", 0)
    for pin, offset in (("B", 0), ("VDD", iso.deep_tap), ("VSS", iso.substrate_tap)):
        ring = guard_ring(tech, width + 2 * offset, height + 2 * offset, well=False, deep=pin == "VDD")
        cell.arrays.append((ring, -offset, -offset, 1, 1, 0, 0))
        bar = ring.pins["N"]
        cell.pins[pin] = Pin(bar.y0 - offset, bar.y1 - offset)
    d, p = iso.deep_edge, iso.pwell_edge
    cell.rect(tech.layers["dnwell"], -d, -d, width + d, height + d)
    if iso.nwell_edge is None:
        cell.rect(tech.layers["lvpwell"], -p, -p, width + p, height + p)
    else:
        # SKY130 defines the isolated p-well by the opening in a closed n-well.
        n, layer = iso.nwell_edge, tech.layers["nwell"]
        cell.rect(layer, -n, -n, width + n, -p)
        cell.rect(layer, -n, height + p, width + n, height + n)
        cell.rect(layer, -n, -p, -p, height + p)
        cell.rect(layer, width + p, -p, width + n, height + p)
    return cell
