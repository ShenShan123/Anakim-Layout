"""Folded resistors, MIM arrays and small inter-metal capacitors."""

from functools import lru_cache
import math

from anakim_layout.tech import Tech
from .geometry import Cell, Pin, snap


def resistance(style, width: int, strips: int, length: int) -> float:
    """Foundry-model resistance of equal strips in series. Length is per strip, in nm."""
    ends, per_um = style.widths[width]
    return strips * (ends + per_um * length / 1000)


def _resistor_plan(tech: Tech, value: float):
    """Pick a style, a width and an even number of strips so that the block is compact and mostly body."""
    style = next(s for s in tech.resistors if value >= s.minimum)
    best = None
    for width, (ends, per_um) in style.widths.items():
        pitch = width + 850
        max_strips = 2 if tech.name == "sky130" and style.name == "RLO" else 80
        for strips in range(2, max_strips + 1, 2):
            length = snap((value / strips - ends) / per_um * 1000, tech.grid)
            if length < 600:
                break
            tall, wide = length + 5000, strips * pitch + 1000
            score = tall * wide * (1 + 0.15 * abs(math.log(tall / wide))) * (1 + 2 * strips * ends / value)
            if best is None or score < best[0]:
                best = (score, style, width, strips, length)
    if best is None:
        raise ValueError(f"no resistor plan for {value} ohm on {tech.name}")
    return best[1:]


@lru_cache(maxsize=None)
def resistor(tech: Tech, value: float) -> Cell:
    """A folded resistor. Terminals A and B are met2 bars above the strips."""
    style, width, strips, length = _resistor_plan(tech, value)
    layers, poly = tech.layers, style.name == "RHI" or tech.name != "sky130"
    cell = Cell(f"res_{style.name.lower()}_{width}_{strips}x{length}", 0)
    pitch = width + 850
    head = {"sky130": 2160 if poly else 1000, "gf180mcu": 900}[tech.name]
    total = (strips - 1) * pitch + width
    cell.slots = max(2, math.ceil((total + 1600) / tech.slot))
    x0 = snap((cell.slots * tech.slot - total) / 2, tech.grid)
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
    left, right = tech.slot // 2 - tech.riser_end, cell.slots * tech.slot - tech.slot // 2 + tech.riser_end
    bar, top = 700, length + head
    for pin, strip, y in (("A", contacts[0], top + 500), ("B", contacts[-1], top + 500 + bar + 400)):
        room = max(width, 700)
        cx = snap(strip + width / 2, tech.grid)
        half = snap(room / 2, tech.grid)
        cell.rect(met1, strip, top - 100, strip + width, y + bar)
        cell.rect(met1, cx - half, y, cx + half, y + bar)
        cell.cuts(tech, "via1", cx - half, y, cx + half, y + bar, 80 if tech.name == "sky130" else 120)
        cell.rect(layers["met2"], min(left, cx - half), y, max(right, cx + half), y + bar)
        cell.pins[pin] = Pin(y, y + bar)
    cell.info = dict(kind="R", style=style.name, width=width, strips=strips, length=length, nominal=value,
                     drawn=resistance(style, width, strips, length))
    return cell


def _capacitor_sides(area: float, edge: float, value: float, low: int, high: int, grid: int):
    """Rectangle (w, l) in nm closest to a value, near square."""
    a, e = area * 1e-6, edge * 1e-3  # per nm2 and per nm
    side = (-4 * e + math.sqrt(16 * e * e + 4 * a * value)) / (2 * a)
    if not low <= side <= high:
        raise ValueError(f"capacitor side {side:.0f} nm outside {low}..{high}")
    best = None
    for k in range(-40, 41):
        w = snap(side, grid) + k * grid
        length = snap((value - 2 * e * w) / (a * w + 2 * e), grid)
        if low <= w <= high and low <= length <= high:
            error = abs(a * w * length + 2 * e * (w + length) - value) / value
            if best is None or (error, abs(w - length)) < best[0]:
                best = ((error, abs(w - length)), w, length)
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
def mim(tech: Tech, value: float) -> Cell:
    """An array of identical MIM units on one bottom plate. A is the bottom plate, B the top."""
    m, layers = tech.mim, tech.layers
    biggest = m["area"] * m["side_max"] ** 2 * 1e-6 + 4 * m["edge"] * m["side_max"] * 1e-3
    units = max(1, math.ceil(value / biggest))
    columns = math.ceil(math.sqrt(units))
    rows = math.ceil(units / columns)
    units = columns * rows
    w, h = _capacitor_sides(m["area"], m["edge"], value / units, m["side_min"], m["side_max"], tech.grid)
    unit = _mim_unit(tech, w, h)
    dx, dy = w + m["gap"], h + m["gap"]
    wide, tall = columns * dx - m["gap"], rows * dy - m["gap"]
    # An even number of slots puts the centre between two columns. Keep every
    # contact inside the plate even for a minimum-size, single-unit MIM.
    slots = 2 * math.ceil((wide + 2 * m["bottom"] + 2 * m["clear"]) / (2 * tech.slot))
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
    cell.pins = {"A": Pin(pad0, pad1, a_slots), "B": Pin(pad0, pad1, b_slots)}
    drawn = units * (m["area"] * w * h * 1e-6 + 2 * m["edge"] * (w + h) * 1e-3)
    cell.info = dict(kind="C", style="CMIM", width=w, length=h, units=units, nominal=value, drawn=drawn)
    return cell


@lru_cache(maxsize=None)
def plate(tech: Tech, value: float) -> Cell:
    """A met3-over-met2 capacitor for values below the smallest MIM. A is the lower plate, B the upper."""
    m, layers = tech.plate, tech.layers
    w, h = _capacitor_sides(m["area"], m["edge"], value, m["side_min"], 60000, tech.grid)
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
    cell.pins = {"A": Pin(h, h + over), "B": Pin(h + over, h + over + 800, (slot,))}
    drawn = m["area"] * w * h * 1e-6 + 2 * m["edge"] * (w + h) * 1e-3
    cell.info = dict(kind="C", style="CPLT", width=w, length=h, units=1, nominal=value, drawn=drawn)
    return cell


def capacitors(tech: Tech, value: float) -> list:
    """Cells that add up to a value, split so that no bottom plate exceeds the allowed MIM area."""
    m = tech.mim
    if value < m["minimum"]:
        return [plate(tech, value)]
    parts = math.ceil(value / (m["area"] * m["sheet"] * 1e-6))
    return [mim(tech, value / parts)] * parts
