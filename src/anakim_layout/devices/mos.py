"""Planar MOS and tap rings adapted from gLayout's fet, via_gen and guardring.

Copyright (c) 2024 OpenFASOC Team. See licenses/gLayout-MIT.txt.
The supported Anakim cells have one row of fingers, one shared row tap,
and gate, drain and source bars on met2. Generate their masks directly.
"""

from decimal import Decimal, ROUND_CEILING
from functools import lru_cache
import math

from anakim_layout.tech import Tech
from .geometry import Cell, Pin, snap


def _array(center, length, pitch, enclosure=0, reserve=0):
    """Centred cut coordinates. Reserve one pitch at the ends of a tap or diffusion."""
    # Keep gLayout's micrometre floor operation at exact pitch boundaries.
    count = math.floor((length / 1000 - enclosure / 1000) / (pitch / 1000))
    count = max(1, count - reserve)
    start = center - (count - 1) * pitch // 2
    return range(start, start + count * pitch, pitch)


def _square(cell, layer, x, y, side):
    r = side // 2
    cell.rect(layer, x - r, y - r, x + r, y + r)


def _stack(cell, tech, x, y, include_contact=True):
    """A via1 cut and its lower pad, with met2 supplied by the surrounding bar."""
    if include_contact:
        _square(cell, tech.layers["contact"], x, y, tech.cut["contact"][0])
    _square(cell, tech.layers["via1"], x, y, tech.cut["via1"][0])
    pad = max(tech.mos.via_bottom, tech.mos.contact_pad) if include_contact else tech.mos.via_bottom
    _square(cell, tech.layers["met1"], x, y, pad)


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
def transistor(tech: Tech, kind: str, width: int, fingers: int) -> Cell:
    """One diffusion strip with alternating source/drain contacts and a common gate."""
    r, layers = tech.mos, tech.layers
    if kind not in ("nmos", "pmos") or fingers < 1:
        raise ValueError(f"invalid transistor {kind} with {fingers} fingers")
    if width < max(r.contact_pad, r.via_top) or width % (2 * tech.grid):
        raise ValueError(f"unsupported {tech.name} channel width {width} nm")
    contact = tech.cut["contact"][0]
    pitch = tech.length + max(r.contact_pad, contact + 2 * r.poly_gap)
    diff_width = fingers * pitch + max(r.contact_pad, r.via_top) + 2 * r.diff_enclosure
    slots = max(3, math.ceil((diff_width + 2 * r.implant + tech.cell_gap) / tech.slot))
    cell = Cell(f"{kind}_w{width}_nf{fingers}", slots)
    cx = slots * tech.pitch
    cy, gate, source, drain = _bar_positions(tech, width)
    low, high = cy - width // 2, cy + width // 2
    left, right = cx - diff_width // 2, cx + diff_width // 2
    cell.rect(layers["diff"], left, low, right, high)
    e = r.implant
    cell.rect(layers["nplus" if kind == "nmos" else "pplus"], left - e, low - e, right + e, high + e)

    # Contacts and vias on the diffusion are separate arrays with different pitches.
    contacts = _array(cy, width, sum(tech.cut["contact"]), reserve=1)
    via_pitch = max(r.via_bottom + r.met1_space, sum(tech.cut["via1"]))
    via_margin = r.via_top - tech.cut["via1"][0]
    vias = _array(cy, width, via_pitch, via_margin)
    first = cx - fingers * pitch // 2
    half = r.via_top // 2
    bottom = r.via_bottom // 2
    strap = r.contact_pad // 2
    for i in range(fingers + 1):
        x = first + i * pitch
        bar = source if i % 2 == 0 else drain
        cell.rect(layers["met1"], x - strap, bar - bottom, x + strap, high)
        for y in contacts:
            _square(cell, layers["contact"], x, y, contact)
        for y in vias:
            _square(cell, layers["via1"], x, y, tech.cut["via1"][0])
        if bottom > strap:
            cell.rect(layers["met1"], x - bottom, vias[0] - bottom, x + bottom, vias[-1] + bottom)
        cell.rect(layers["met2"], x - half, low, x + half, high)
        _stack(cell, tech, x, bar, include_contact=False)
        if i < fingers:
            gate_x = x + pitch // 2
            cell.rect(layers["poly"], gate_x - tech.length // 2, low - r.poly_end,
                      gate_x + tech.length // 2, gate.y0)

    gate_width = (fingers - 1) * pitch + tech.length
    cell.rect(layers["poly"], cx - gate_width // 2, gate.y0, cx + gate_width // 2, gate.y1)
    for x in _array(cx, gate_width, max(r.contact_pad, r.via_bottom) + r.met1_space, via_margin):
        _stack(cell, tech, x, gate.y)
    cell.pins = {"G": gate, "S": Pin(source - half, source + half), "D": Pin(drain - half, drain + half)}
    edge = tech.pitch - tech.riser_end
    for pin in cell.pins.values():
        cell.rect(layers["met2"], edge, pin.y0, slots * tech.slot - edge, pin.y1)
    return cell


@lru_cache(maxsize=256)
def guard_ring(tech: Tech, width: int, height: int, well: bool) -> Cell:
    """Shared tap around an opening with lower left at (0, 0). Connect all four corners."""
    r, layers = tech.mos, tech.layers
    cell = Cell(f"ring_{'n' if well else 'p'}_{width}_{height}", 0)
    tap = r.tap_width
    for name, inset in (("tap", 0), ("nplus" if well else "pplus", r.tap_implant)):
        outer = tap + inset
        layer = layers[name]
        for y in (-outer, height - inset):
            cell.rect(layer, -outer, y, width + outer, y + outer + inset)
        for x in (-outer, width - inset):
            cell.rect(layer, x, inset, x + outer + inset, height - inset)
    if well:
        margin = tap + r.tap_implant + tech.well
        cell.rect(layers["nwell"], -margin, -margin, width + margin, height + margin)

    vhalf = max(tap, r.contact_pad) // 2
    hhalf = max(tap, r.via_top, r.contact_pad) // 2
    ys = _array(height // 2, height, sum(tech.cut["contact"]), reserve=1)
    pad = max(r.contact_pad, r.via_bottom)
    xs = _array(width // 2, width, pad + r.met1_space, r.via_top - tech.cut["via1"][0], reserve=1)
    for x in (-tap // 2, width + tap // 2):
        cell.rect(layers["met1"], x - vhalf, -tap // 2 - hhalf, x + vhalf, height + tap // 2 + hhalf)
        for y in ys:
            _square(cell, layers["contact"], x, y, tech.cut["contact"][0])
    for side, y in (("S", -tap // 2), ("N", height + tap // 2)):
        cell.pins[side] = Pin(y - hhalf, y + hhalf)
        edge = tap // 2 + vhalf
        cell.rect(layers["met2"], -edge, y - hhalf, width + edge, y + hhalf)
        cell.rect(layers["met1"], xs[0] - pad // 2, y - pad // 2, xs[-1] + pad // 2, y + pad // 2)
        for x in xs:
            _square(cell, layers["contact"], x, y, tech.cut["contact"][0])
            _square(cell, layers["via1"], x, y, tech.cut["via1"][0])
        # Align each corner via stack to the outside of the vertical strap.
        for x in (-edge + hhalf, width + edge - hhalf):
            _stack(cell, tech, x, y, include_contact=False)
    return cell
