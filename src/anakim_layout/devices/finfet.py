"""ASAP7 RVT strips. Each gate crosses NFIN horizontal fins in a shared ACTIVE region."""

import math

from .geometry import Cell, Pin


def _cut(cell, tech, name, x, y):
    half = tech.cut[name][0] // 2
    cell.rect(tech.layers[name], x - half, y - half, x + half, y + half)


def _strip(cell, tech, first, last, low, high, nselect):
    """One fin array, including both dummy gates. A tap has just one SDT column."""
    r, layers = tech.mos, tech.layers
    pitch, fp = r.gate_pitch, r.fin_pitch
    left, right = first - pitch, last + pitch
    cell.rect(layers["diff"], first - r.active_end, low, last + r.active_end, high)
    cell.rect(layers["nplus" if nselect else "pplus"], left, low - 2 * fp, right, high + 4 * fp)
    inset = (fp - r.fin_width) // 2
    for y in range(low, high, fp):
        cell.rect(layers["fin"], left, y + inset, right, y + fp - inset)
    # Terminate straight gate lines with a full-width cut at each end.
    for y in (low - fp, high + 3 * fp):
        cell.rect(layers["gcut"], left, y - 10, right, y + 10)
    half = tech.length // 2
    for x in range(first - pitch // 2, right, pitch):
        cell.rect(layers["poly"], x - half, low - fp, x + half, high + 3 * fp)
    half = r.sdt_width // 2
    for x in range(first, last + 1, pitch):
        for layer in ("sdt", "lisd"):
            cell.rect(layers[layer], x - half, low, x + half, high)


def strip(tech, kind, nfin, fingers, split):
    """Build the local interconnect. The MOS bar generator assigns the M2 access slots."""
    r, layers = tech.mos, tech.layers
    if type(nfin) is not int or not 1 <= nfin <= r.max_fins:
        raise ValueError(f"unsupported {tech.name} fin count {nfin}")
    pitch, height = r.gate_pitch, nfin * r.fin_pitch
    slots = max(5 if split else 3, math.ceil((fingers + 4) * pitch / tech.slot))
    name = f"{kind}_nfin{nfin}_nf{fingers}"
    cell = Cell("AB_" + name if split else name, slots, info=dict(nfin=nfin, fingers=fingers))
    # All gates, including the dummies, are half a gate pitch from the global origin.
    first = (slots * tech.slot - fingers * pitch) // (2 * pitch) * pitch
    last = first + fingers * pitch
    _strip(cell, tech, first, last, 0, height, kind == "nmos")
    half = tech.trunk // 2
    source, drain, gate = -pitch, -2 * pitch, height + pitch
    group = fingers // 2 if split else fingers
    parity = group % 2 if split else 0
    for i, x in enumerate(range(first, last + 1, pitch)):
        bar = source if i % 2 == parity else drain
        # One V0 every other fin inside the LISD column. The individual M1
        # runs cross the source bar without a via on their way to the drain.
        ys = range(r.fin_pitch // 2, height, 2 * r.fin_pitch)
        for y in ys:
            _cut(cell, tech, "contact", x, y)
        cell.rect(layers["met1"], x - half, bar - tech.riser_end, x + half, ys[-1] + tech.riser_end)
        _cut(cell, tech, "via1", x, bar)

    for start in range(first, last, group * pitch):
        gates = range(start + pitch // 2, start + group * pitch, pitch)
        over = tech.length // 2 + tech.grid
        cell.rect(layers["lig"], gates[0] - over, gate - r.lig_height // 2,
                  gates[-1] + over, gate + r.lig_height // 2)
        for x in gates:
            # The central two gates are reached through LIG to clear the split in M2.
            if split and abs(x - slots * tech.pitch) == pitch // 2:
                continue
            _cut(cell, tech, "contact", x, gate)
            cell.rect(layers["met1"], x - half, gate - tech.riser_end, x + half, gate + tech.riser_end)
            _cut(cell, tech, "via1", x, gate)
    return cell, Pin(gate - half, gate + half), Pin(source - half, source + half), Pin(drain - half, drain + half)


def taps(tech, width, height, well, isolated):
    """Paired substrate/well taps. M1 joins each pair to the channel-facing M2 bar."""
    fp, iso = tech.fin_pitch, tech.isolation
    kind = "iso" if isolated else "n" if well else "p"
    cell = Cell(f"ring_{kind}_{width}_{height}", 0)
    layers = tech.layers

    def bank(pin, offset, distance, nselect):
        a, b = -offset, width + offset
        south, north = -distance, height + distance
        half = tech.trunk // 2
        for x in (a, b):
            for y in (south, north):
                _strip(cell, tech, x, x, y - fp, y + fp, nselect)
                _cut(cell, tech, "contact", x, y)
            cell.rect(layers["met1"], x - half, south - tech.riser_end, x + half, north + tech.riser_end)
            _cut(cell, tech, "via1", x, north)
        cell.rect(layers["met2"], a - tech.riser_end, north - half, b + tech.riser_end, north + half)
        cell.pins[pin] = Pin(north - half, north + half)

    bank("B" if isolated else "N", 0, 3 * fp, well)
    if isolated:
        # The block extractor treats a closed WELL opening as a separate
        # substrate region. No deep-well mask exists in the predictive kit.
        inner, outer = iso.pwell_edge, iso.nwell_edge
        layer = layers["nwell"]
        cell.rect(layer, -outer, -outer, width + outer, -inner)
        cell.rect(layer, -outer, height + inner, width + outer, height + outer)
        cell.rect(layer, -outer, -inner, -inner, height + inner)
        cell.rect(layer, width + inner, -inner, width + outer, height + inner)
        bank("VDD", tech.slot, iso.deep_tap, True)
        bank("VSS", iso.substrate_tap, iso.substrate_tap, False)
    elif well:
        margin = 8 * fp
        cell.rect(layers["nwell"], -tech.well, -margin, width + tech.well, height + margin)
    return cell
