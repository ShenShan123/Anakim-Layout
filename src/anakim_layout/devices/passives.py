"""Folded resistors, MIM arrays and small inter-metal capacitors."""

from functools import lru_cache
import math

from anakim_layout.tech import Tech
from .geometry import Cell, Pin, snap


def resistance(style, width: int, strips: int, length: int) -> float:
    """Nominal resistance of equal strips in series. Length is per strip, in nm."""
    ends, per_um = style.widths[width]
    return strips * (ends + per_um * length / 1000)


def _resistor_plan(tech: Tech, value: float, aspect: float, height=None, width_limit=None):
    """Pick a style, a width and an even number of strips so that the block is compact and mostly body."""
    style = next(s for s in tech.resistors if value >= s.minimum)
    best = None
    for width, (ends, per_um) in style.widths.items():
        pitch = width + tech.strip_gap
        max_strips = 2 if tech.name == "sky130" and style.name == "RLO" else 80
        if height and style.name == "RHI":
            # Outlying ladder end resistors may need more folds to stay
            # within the same row height as hundreds of smaller elements.
            max_strips = 512
        for strips in range(2, max_strips + 1, 2):
            length = snap((value / strips - ends) / per_um * 1000, tech.grid)
            if length < 600:
                break
            total = strips * pitch - tech.strip_gap
            if (total + 800) * length < style.sab_area:  # GF180 SB.13
                continue
            tall = length + tech.resistor_overhead
            wide = total + 2 * tech.resistor_margin
            score = tall * wide * (1 + abs(math.log(wide / tall / aspect))) * (1 + 2 * strips * ends / value)
            if height:
                score = max(0, tall - height), math.ceil(wide / tech.slot), score
            if width_limit:
                score = max(0, wide - width_limit), tall, score
            if best is None or score < best[0]:
                best = (score, style, width, strips, length)
    if best is None and tech.name == "gf180mcu" and style.name == "RLO":
        # The end resistance of two folded strips can exceed the target
        # for power-grid links. Contact a single strip at opposite ends.
        for width, (ends, per_um) in style.widths.items():
            length = snap((value - ends) / per_um * 1000, tech.grid)
            if length >= 600 and abs(resistance(style, width, 1, length) / value - 1) <= .01:
                return style, width, 1, length
    if best is None:
        raise ValueError(f"no resistor plan for {value} ohm on {tech.name}")
    return best[1:]


def _contacted_poly(cell, tech, x0, width, strips, length):
    """Fold FreePDK45 poly with one row of contacts per head and alternating M1 bridges."""
    layers, pad = tech.layers, tech.mos.contact_pad
    pitch = width + tech.strip_gap
    cut = tech.cut["contact"][0]
    side = (pad - cut) // (2 * tech.grid) * tech.grid
    for i in range(strips):
        x = x0 + i * pitch
        cell.rect(layers["poly"], x, -pad, x + width, length + pad)
        cell.rect(layers["polyres"], x, 0, x + width, length)
        bridge_y = length if i % 2 else -pad
        for y in (-pad, length):
            cell.cuts(tech, "contact", x, y + side, x + width, y + side + cut)
            if y == length and i in (0, strips - 1):
                # Stack via1 over each terminal contact. Both outer heads face the channel.
                pin, slot = ("A", 0) if i == 0 else ("B", cell.slots - 1)
                cx = slot * tech.slot + tech.pitch
                left, right = x - side, x + width + side
                cell.rect(layers["met1"], left, y, right, y + pad)
                cell.cuts(tech, "via1", x, y + side, x + width, y + side + cut)
                cell.rect(layers["met2"], min(left, cx - tech.riser_end), y,
                          max(right, cx + tech.riser_end), y + pad)
                cell.pins[pin] = Pin(y, y + pad)
            elif y == bridge_y:
                cell.rect(layers["met1"], x - side, y, x + pitch + width + side, y + pad)


def _metal_resistor(cell, tech, x0, width, strips, length):
    """Fold an M1 wire. Only the two terminals rise to the M2 access bars."""
    layers = tech.layers
    pitch, pad = width + tech.strip_gap, tech.resistor_overhead // 2
    for i in range(strips):
        x = x0 + i * pitch
        cell.rect(layers["met1"], x, -pad, x + width, length + pad)
        cell.rect(layers["met1res"], x, 0, x + width, length)
        if i < strips - 1:
            y = length if i % 2 else -pad
            cell.rect(layers["met1"], x, y, x + pitch + width, y + pad)
    half, cy = tech.cut["via1"][0] // 2, length + pad // 2
    for pin, strip, slot in (("A", 0, 0), ("B", strips - 1, cell.slots - 1)):
        x = x0 + strip * pitch + width // 2
        cx = slot * tech.slot + tech.pitch
        cell.rect(layers["via1"], x - half, cy - half, x + half, cy + half)
        cell.rect(layers["met2"], min(cx, x) - tech.riser_end, cy - half,
                  max(cx, x) + tech.riser_end, cy + half)
        cell.pins[pin] = Pin(cy - half, cy + half)


def _ics55_poly(cell, tech, x0, width, strips, length, blocked):
    """P+ poly with the strip ends defined by SAB or by the inner CT edges."""
    layers = tech.layers
    pitch = width + tech.strip_gap
    right = x0 + (strips - 1) * pitch + width
    gap = 210 if blocked else 0
    head = gap + 200
    cell.rect(layers["pplus"], x0 - 200, -head - 200, right + 200, length + head + 200)
    if blocked:
        cell.rect(layers["sab"], x0 - 220, 0, right + 220, length)
    cut = tech.cut["contact"][0]
    for i in range(strips):
        x = x0 + i * pitch
        cell.rect(layers["poly"], x, -head, x + width, length + head)
        cell.rect(layers["polyres"], x - 200, 0, x + width + 200, length)
        for sign, edge in ((-1, 0), (1, length)):
            y = edge + sign * (gap + cut // 2)
            cell.cuts(tech, "contact", x + 50, y - cut // 2, x + width - 50, y + cut // 2)
            if sign == 1 and i in (0, strips - 1):
                name, slot = ("A", 0) if i == 0 else ("B", cell.slots - 1)
                cx = slot * tech.slot + tech.pitch
                cell.rect(layers["met1"], x, y - 120, x + width, y + 120)
                cell.cuts(tech, "via1", x + 50, y - cut // 2, x + width - 50, y + cut // 2)
                cell.rect(layers["met2"], min(x, cx - 180), y - 120, max(x + width, cx + 180), y + 120)
                cell.pins[name] = Pin(y - 120, y + 120)
            elif (i % 2 == 0) == (sign == -1):
                cell.rect(layers["met1"], x, y - 120, x + pitch + width, y + 120)


@lru_cache(maxsize=None)
def resistor(tech: Tech, value: float, aspect: float = 1, *, height=None, width_limit=None) -> Cell:
    """A folded resistor, or a straight link with opposite-end pads for low resistance."""
    style, width, strips, length = _resistor_plan(tech, value, aspect, height, width_limit)
    layers, poly = tech.layers, style.name == "RHI" or tech.name != "sky130"
    cell = Cell(f"res_{style.name.lower()}_{width}_{strips}x{length}", 0)
    pitch = width + tech.strip_gap
    total = (strips - 1) * pitch + width
    cell.slots = max(2, math.ceil((total + 2 * tech.resistor_margin) / tech.slot))
    x0 = snap((cell.slots * tech.slot - total) / 2, tech.grid)
    cell.info = dict(kind="R", style=style.name, width=width, strips=strips, length=length, nominal=value,
                     drawn=resistance(style, width, strips, length))
    if tech.name == "asap7":
        _metal_resistor(cell, tech, x0, width, strips, length)
        return cell
    if tech.name == "freepdk45":
        _contacted_poly(cell, tech, x0, width, strips, length)
        return cell
    if tech.name == "icsprout55":
        _ics55_poly(cell, tech, x0, width, strips, length, style.name == "RHI")
        return cell
    head = {"sky130": 2160 if poly else 1000, "gf180mcu": 900}[tech.name]
    body, contacts = layers["poly"] if poly else layers["met1"], []
    for i in range(strips):
        x = x0 + i * pitch
        cell.rect(body, x, -head, x + width, length + head)
        for y in (length, -head):
            low, high = (y + 80, y + 2080) if tech.name == "sky130" else (y + 300, y + head - 100)
            if tech.name == "sky130" and poly:  # Precision resistors take 0.19 x 2.0 um contacts only.
                n = (width - 160 - 190) // 700 + 1
                start = x + snap((width - 190 - (n - 1) * 700) / 2, 5)
                for k in range(n):
                    cell.rect(layers["contact"], start + k * 700, low, start + k * 700 + 190, high)
            elif poly:
                cell.cuts(tech, "contact", x, low, x + width, high, 100)
        contacts.append(x)
    marker = layers["polyres"] if poly else layers["met1res"]
    if tech.name == "sky130" and poly:
        cell.rect(marker, x0, 0, x0 + total, length)
        for name, margin in (("rpm", 250), ("pplus", 250), ("npc", 250)):
            cell.rect(layers[name], x0 - margin, -head - margin, x0 + total + margin, length + head + margin)
    elif tech.name == "sky130":
        cell.rect(marker, x0, 0, x0 + total, length)
    else:
        for x in contacts:  # The marker must coincide with the resistor length and cover its width.
            cell.rect(marker, x - 280, 0, x + width + 280, length)
        cell.rect(layers["pplus"], x0 - 400, -head - 400, x0 + total + 400, length + head + 400)
        if style.name == "RHI":
            cell.rect(layers["sab"], x0 - 400, 0, x0 + total + 400, length)
    # Local metal joins neighbouring heads: bottoms 0-1, 2-3, tops 1-2, 3-4.
    met1 = layers["met1"]
    if poly:
        for x in contacts:
            cell.rect(met1, x, length + (80 if tech.name == "sky130" else 200), x + width, length + head)
            cell.rect(met1, x, -head, x + width, -(80 if tech.name == "sky130" else 200))
    for i in range(strips - 1):
        a, b = contacts[i], contacts[i + 1] + width
        if i % 2 == 0:
            cell.rect(met1, a, -head, b, -head + 400)
        else:
            cell.rect(met1, a, length + head - 400, b, length + head)
    bar, top = 700, length + head
    for pin, strip, slot in (("A", contacts[0], 0), ("B", contacts[-1], cell.slots - 1)):
        if strips == 1 and pin == "B":
            top = -head - bar
        room = max(width, 700)
        cx = snap(strip + width / 2, tech.grid)
        half = snap(room / 2, tech.grid)
        x = slot * tech.slot + tech.pitch
        cell.rect(met1, cx - half, top, cx + half, top + bar)
        cell.cuts(tech, "via1", cx - half, top, cx + half, top + bar, 80 if tech.name == "sky130" else 120)
        cell.rect(layers["met2"], min(x - tech.riser_end, cx - half), top,
                  max(x + tech.riser_end, cx + half), top + bar)
        cell.pins[pin] = Pin(top, top + bar)
    return cell


def _capacitor_sides(area: float, edge: float, value: float, low: int, high: int, grid: int, aspect: float):
    """Solve C = a*w*h + 2*e*(w+h) near a desired width/height ratio."""
    a, e = area * 1e-6, edge * 1e-3  # per nm2 and per nm

    def opposite(side):
        return (value - 2 * e * side) / (a * side + 2 * e)

    b = e * (1 + aspect)
    target = (math.sqrt(b * b + a * value * aspect) - b) / a
    target = max(low, opposite(high), min(target, high, opposite(low)))
    best = None
    for k in range(-40, 41):
        w = snap(target, grid) + k * grid
        length = snap(opposite(w), grid)
        if low <= w <= high and low <= length <= high:
            error = abs(a * w * length + 2 * e * (w + length) - value) / value
            if best is None or (error, abs(w - target)) < best[0]:
                best = ((error, abs(w - target)), w, length)
    if best is None:
        raise ValueError(f"no capacitor rectangle for {value} F within {low}..{high} nm")
    return best[1], best[2]


@lru_cache(maxsize=None)
def _mim_unit(tech: Tech, w: int, h: int) -> Cell:
    m, layers = tech.mim, tech.layers
    cell = Cell(f"mim_{w}x{h}", 0)
    cell.rect(layers["mimtop"], 0, 0, w, h)
    cell.cuts(tech, "via4", 0, 0, w, h, m["cut_in"], m["cut_pitch"] if min(w, h) > 4000 else None)
    if "capmk" in layers:
        cell.rect(layers["capmk"], -400, -400, w + 400, h + 400)
        cell.rect(layers["mimlen"], 0, -100, w, 0)
    return cell


@lru_cache(maxsize=None)
def mim(tech: Tech, value: float, aspect: float = 1) -> Cell:
    """An array of identical MIM units on one bottom plate. A is the bottom plate, B the top."""
    m, layers = tech.mim, tech.layers
    if m is None:
        raise ValueError(f"no dedicated MIM capacitor on {tech.name}")
    biggest = m["area"] * m["side_max"] ** 2 * 1e-6 + 4 * m["edge"] * m["side_max"] * 1e-3
    # Tile each axis independently. A long, narrow array can need extra
    # units even when the full capacitance fits a single square unit.
    columns = math.ceil(math.sqrt(value / biggest * aspect))
    rows = math.ceil(math.sqrt(value / biggest / aspect))
    units = columns * rows
    w, h = _capacitor_sides(m["area"], m["edge"], value / units, m["side_min"], m["side_max"],
                            tech.grid, aspect * rows / columns)
    unit = _mim_unit(tech, w, h)
    dx, dy = w + m["gap"], h + m["gap"]
    wide, tall = columns * dx - m["gap"], rows * dy - m["gap"]
    # Reserve half the 1.2 um plate spacing on either side. For the narrowest
    # units, centre the plate between two slots to fit both terminal pads.
    slots = math.ceil((wide + 2 * m["bottom"] + m["plate_space"]) / tech.slot)
    if wide < 2 * tech.slot + 400:
        slots += slots % 2
    cell = Cell(f"mimcap_{columns}x{rows}_{w}x{h}", slots)
    x = snap((slots * tech.slot - wide) / 2, tech.grid)
    cell.arrays.append((unit, x, 0, columns, rows, dx, dy))
    half = 200
    first = math.ceil((x + half - tech.pitch) / tech.slot)
    ns = min(6, max(1, slots // 6), slots // 2 - first)
    if ns < 1:
        raise ValueError(f"no contact columns for {cell.name}")
    a_slots = tuple(range(first, first + ns))
    b_slots = tuple(slots - 1 - s for s in a_slots)

    # Rectangular plates avoid narrow notches around the leads. On GF180,
    # MIMTM.10 requires the bottom plate to step up before dropping to met3.
    edge = tall + m["bottom"] + m["clear"]
    pad0, pad1 = edge + 700, edge + 1700
    bridge = tech.name == "gf180mcu"
    cell.rect(layers["met4"], x - m["bottom"], -m["bottom"], x + wide + m["bottom"], edge)
    cell.rect(layers["met5"], x, 0, x + wide, tall if bridge else pad1)
    for s in (*a_slots, *b_slots):
        c = s * tech.slot + tech.pitch
        left, right = c - half, c + half
        if bridge:
            if s in a_slots:
                cell.rect(layers["met5"], left, edge - 700, right, pad1)
                cell.cuts(tech, "via4", left, edge - 700, right, edge, half - tech.cut["via4"][0] // 2)
            else:
                cell.rect(layers["met5"], left, tall - 400, right, pad1)
        if bridge or s in b_slots:
            cell.rect(layers["met4"], left, pad0, right, pad1)
            cell.cuts(tech, "via4", left, pad0, right, pad1, half - tech.cut["via4"][0] // 2)
            low, high = pad0, pad1
        else:
            low, high = edge - 1000, edge
        cell.rect(layers["met3"], left, low, right, pad1)
        cell.cuts(tech, "via3", left, low, right, high, half - tech.cut["via3"][0] // 2)
    cell.pins = {"A": Pin(pad0, pad1, a_slots, via=False), "B": Pin(pad0, pad1, b_slots, via=False)}
    drawn = units * (m["area"] * w * h * 1e-6 + 2 * m["edge"] * (w + h) * 1e-3)
    cell.info = dict(kind="C", style="CMIM", width=w, length=h, units=units, nominal=value, drawn=drawn)
    return cell


def _striped_plate(tech, value, aspect):
    """Parallel M2/M3 overlaps with separate buses beyond opposite ends."""
    m, slot = tech.plate, tech.slot
    area = value / m["area"] * 1e6
    target = math.sqrt(area * aspect)
    count = math.ceil(target / m["stripe_max"])
    w = max(m["side_min"], snap(target / count, slot))
    h = snap(area / (count * w), tech.grid)
    pitch = w + m["gap"]
    left = 2 * slot
    right = left + (count - 1) * pitch + w
    cell = Cell(f"platecap_{count}x{w}x{h}", right // slot)
    m2, m3 = tech.layers["met2"], tech.layers["met3"]
    for i in range(count):
        x = left + i * pitch
        for layer in (m2, m3, tech.marker):
            cell.rect(layer, x, 0, x + w, h)
    # The left riser drops onto M2 outside the M3 bus. The right riser
    # terminates directly on M3. Neither adds to the plate overlap.
    x = tech.pitch - 120
    cell.rect(m2, x, -240, right, 0)
    cell.rect(m2, x, 0, x + 240, h + 240)
    cell.rect(m3, left, h, right, h + 240)
    cell.pins = {"A": Pin(h, h + 240), "B": Pin(h, h + 240, via=False)}
    cell.info = dict(kind="C", style="CPLT", width=w, length=h, units=count, nominal=value,
                     drawn=count * w * h * m["area"] * 1e-6)
    return cell


@lru_cache(maxsize=None)
def plate(tech: Tech, value: float, aspect: float = 1) -> Cell:
    """A met3-over-met2 capacitor. A is the lower plate, B the upper."""
    m, layers = tech.plate, tech.layers
    if "stripe_max" in m:
        return _striped_plate(tech, value, aspect)
    w, h = _capacitor_sides(m["area"], m["edge"], value, max(m["side_min"], tech.slot + 600),
                            m.get("side_max", 60000), tech.grid, aspect)
    drawn = m["area"] * w * h * 1e-6 + 2 * m["edge"] * (w + h) * 1e-3
    if tech.mim is None:
        # Extend only the bottom plate to the left. Its via and riser clear
        # the upper plate. The right riser lands directly on the upper edge.
        clear = m["clearance"]
        ledge = clear + tech.slot + 2 * tech.riser_end
        slots = math.ceil((w + ledge + 2 * clear) / tech.slot)
        cell = Cell(f"platecap_{w}x{h}", slots)
        x = snap((slots * tech.slot - w - ledge) / 2, tech.grid)
        cell.rect(layers["met2"], x, 0, x + ledge + w, h)
        cell.rect(layers["met3"], x + ledge, 0, x + ledge + w, h)
        cell.rect(tech.marker, x + ledge, 0, x + ledge + w, h)
        first = math.ceil((x + tech.riser_end - tech.pitch) / tech.slot)
        last = (x + ledge + w - tech.riser_end - tech.pitch) // tech.slot
        cell.pins = {"A": Pin(h - 2 * tech.riser_end, h, (first,)),
                     "B": Pin(h - 2 * tech.riser_end, h, (last,), via=False)}
        cell.info = dict(kind="C", style="CPLT", width=w, length=h, units=1, nominal=value, drawn=drawn)
        return cell
    over = 1000
    cell = Cell(f"platecap_{w}x{h}", max(2, math.ceil((w + 2 * over + 600) / tech.slot)))
    x = snap((cell.slots * tech.slot - w) / 2, tech.grid)
    cell.rect(layers["met3"], x, 0, x + w, h)
    cell.rect(tech.marker, x, 0, x + w, h)
    left = min(x - over, tech.pitch - tech.riser_end)
    cell.rect(layers["met2"], left, -over, x + w + over, h + over)
    # Run the upper lead on met4 so the two broad plates remain rectangles
    # and the overlap measured by LVS is exactly the marked area.
    slot = (x + w - 300 - tech.pitch) // tech.slot
    center = slot * tech.slot + tech.pitch
    low, high = center - 200, center + 200
    cell.rect(layers["met4"], low, h - 800, high, h + over + 800)
    cell.rect(layers["met3"], low, h + over, high, h + over + 800)
    for y in (h - 800, h + over):
        cell.cuts(tech, "via3", low, y, high, y + 800, 200 - tech.cut["via3"][0] // 2)
    cell.pins = {"A": Pin(h, h + over), "B": Pin(h + over, h + over + 800, (slot,), via=False)}
    cell.info = dict(kind="C", style="CPLT", width=w, length=h, units=1, nominal=value, drawn=drawn)
    return cell


def capacitors(tech: Tech, value: float, aspect: float = 1) -> list:
    """Cells that add up to a value, split so that no bottom plate exceeds the allowed MIM area."""
    m = tech.mim
    if m is None or value < m["minimum"]:
        return [plate(tech, value, aspect)]
    parts = math.ceil(value / (m["area"] * m["sheet"] * 1e-6))
    return [mim(tech, value / parts, aspect)] * parts
