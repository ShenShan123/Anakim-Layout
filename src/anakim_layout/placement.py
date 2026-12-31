"""Generate compact two-row floorplans, then compare their routed bounding boxes."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import combinations, groupby, islice, product
import json
import math
import re

from anakim_layout.circuit import CONFIG, Circuit, modules
from anakim_layout.devices.geometry import Cell, snap
from anakim_layout.devices.mos import centroid_half, guard_ring, isolated_ring, transistor
from anakim_layout.devices.passives import capacitors, resistor
from anakim_layout.matching import Pair, match, match_block
from anakim_layout.routing import Channel, route
from anakim_layout.tech import Tech

# Targets are width / height. Tall passives can fill the row opposite a
# much shallower bank of switches. Evaluate the square option first on ties.
ASPECTS = (1, 0.75, 1.5, 0.5, 2, 1 / 3, 3, 0.25, 4, 1 / 6, 6, 1 / 8, 1.25, 0.625, 2.5, 0.4, 5, 0.2)
BEAM_WIDTH = 512
ROUTED_PLANS = 32
REORDERED_PLANS = 8
WIRE_TRIALS = 1024


@dataclass
class Row:
    """Local coordinates face north. y=0 is the edge nearest the channel."""

    cells: list = field(default_factory=list)
    pins: list = field(default_factory=list)
    pairs: list[tuple[Pair, int]] = field(default_factory=list)  # reflection axis in local nm
    left: int = 0
    right: int = 0
    height: int = 0
    width: int = 0  # Reserved placement width, including lateral clearance
    rail: tuple | None = None  # Body net, inner edge and centre of an unobstructed tap bar
    bank: tuple | None = None  # Polarity and body net of a single bank
    has_well: bool = False  # A well mask extends to the channel edge.
    mim_bottom: dict = field(default_factory=dict)  # Physical bottom plate net by capacitor name

    def append(self, block, x):
        self.rail = None if self.cells else block.rail
        self.has_well |= block.has_well
        if not self.cells:
            self.left = x + block.left
        self.cells.extend((name, cell, px + x, y) for name, cell, px, y in block.cells)
        self.pins.extend((net, px + x, y, via) for net, px, y, via in block.pins)
        self.pairs.extend((pair, axis + x) for pair, axis in block.pairs)
        self.mim_bottom.update(block.mim_bottom)
        self.right = x + block.right
        self.height = max(self.height, block.height)
        self.width = x + block.width


@dataclass(frozen=True)
class RoutedPlan:
    """The winning local groups and their resolved placement and wiring.

    Groups may be shared with the floorplan cache. Reorder or replace whole
    groups and reroute to make a new plan, leaving their contents untouched.
    """

    rows: tuple[Row, Row]
    channel: Channel
    lower: tuple[Row, ...]
    upper: tuple[Row, ...]
    offset_nm: int
    trunk_multipliers: dict[str, int] = field(default_factory=dict)
    array: bool = False
    port_sides: dict[str, str] = field(default_factory=dict)
    stage_order: tuple[str, ...] = ()
    route_options: dict = field(default_factory=dict)
    alternating: bool = False


def route_plan(circuit: Circuit, tech: Tech, lower, upper, offset_nm, *,
               trunk_multipliers=None, array=False, port_sides=None, stage_order=()) -> RoutedPlan:
    """Join trusted device groups and route once, without floorplan search."""
    lower, upper = tuple(lower), tuple(upper)
    widths = dict(trunk_multipliers or {})
    rows = _rows(lower, upper, offset_nm, tech)
    sides = dict(port_sides or {})
    channel = route(rows, circuit, tech, trunk_multipliers=widths, port_sides=sides)
    return RoutedPlan(rows, channel, lower, upper, offset_nm, widths, array, sides, tuple(stage_order))


@lru_cache(maxsize=1024)
def _bank(tech, devices, pairs, local, alternating=False):
    """Share a tap only between devices of the same polarity and body potential."""
    kind, body = devices[0].kind, devices[0].b
    well = kind == "pmos"
    isolated = not well and body != "VSS" and "pwell" not in tech.layers
    # Nest the matched branches around one axis, with the differential
    # inputs innermost. A lone tail or bias device sits on the axis.
    by_name = {m.name: m for m in devices}
    mates = {p.right for p in pairs}
    paired = mates | {p.left for p in pairs}
    singles = [m for m in devices if m.name not in paired]
    if pairs and local:
        # A bank may contain several independent stages. Keep their
        # pairs adjacent in schematic order to avoid long crossovers.
        partners = {p.left: by_name[p.right] for p in pairs}
        devices = [m for a in devices if a.name not in mates
                   for m in ([a, partners[a.name]] if a.name in partners else [a])]
    elif pairs:
        order = sorted(pairs, key=lambda p: p.role != "differential")
        left = [by_name[p.left] for p in reversed(order)]
        right = [by_name[p.right] for p in order]
        mid = len(singles) // 2
        if len(singles) == 1:
            devices = left + singles + right
        else:
            devices = singles[:mid] + left + right + singles[mid:]
    # Each reflected half of a centroid pair contains both electrical devices.
    halves = {name: (by_name[p.left], by_name[p.right]) for p in pairs if p.common_centroid
              for name in (p.left, p.right)}
    cells = [centroid_half(tech, m.kind, m.width, m.fingers, halves[m.name][0].s == halves[m.name][1].s,
                           alternating=alternating)
             if m.name in halves else transistor(tech, m.kind, m.width, m.fingers) for m in devices]
    bounds = [c.bounds() for c in cells]
    below = tech.row_gap - min(b[1] for b in bounds)
    above = tech.row_gap + max(b[3] for b in bounds)
    width = (sum(c.slots for c in cells) + 1) * tech.slot
    if tech.fin_pitch:
        below = math.ceil(below / tech.fin_pitch) * tech.fin_pitch
    step = tech.fin_pitch or 2 * tech.grid
    height = math.ceil((above + below) / step) * step
    ring = isolated_ring(tech, width, height) if isolated else guard_ring(tech, width, height, well)
    left, low, right, high = ring.bounds()
    margin = tech.isolation.substrate_tap if isolated else 0
    origin = tech.pitch + margin
    block = Row(left=origin + left, right=origin + right, height=high - low,
                width=width + 2 * origin, bank=(kind, body), has_well=well or "pwell" in tech.layers)
    block.cells.append((body + "_TAP", ring, origin, -high))
    if isolated:
        taps = [(body, "B", 0), ("VDD", "VDD", tech.slot), ("VSS", "VSS", margin)]
    else:
        taps = [(body, "N", 0)]
        # ASAP7 V1 cuts require the upper M2 bar to retain its drawn width.
        if not tech.fin_pitch and body == ("VDD" if well else "VSS"):
            block.rail = body, ring.pins["N"].y0 - high, ring.pins["N"].y - high
    for net, pin, offset in taps:
        for x in (origin - offset, origin + width + offset):
            block.pins.append((net, x, ring.pins[pin].y - high, True))
    x = origin + tech.pitch
    origins = {}
    for m, cell in zip(devices, cells, strict=True):
        y = below - high
        origins[m.name] = x + (cell.slots * tech.slot if m.name in mates else 0)
        block.cells.append((m.name, cell, x, y))
        if m.name in halves:
            outer, inner = halves[m.name]
            for key, pin in cell.pins.items():
                device = inner if key.startswith("B") else outer
                net = getattr(device, key[-1].lower())
                for col in pin.slots:
                    if m.name in mates:
                        col = cell.slots - 1 - col
                    block.pins.append((net, x + col * tech.slot + tech.pitch, y + pin.y, True))
            x += cell.slots * tech.slot
            continue
        # Multiple source/drain connections distribute current in wide switches.
        count = min((cell.slots - 1) // 2, (m.fingers + 3) // 4)
        slots = [round(i * (cell.slots - 1) / (2 * count)) for i in range(2 * count + 1)]
        gate = slots.pop(count)
        for key, net, columns in (("S", m.s, slots[::2]), ("G", m.g, [gate]), ("D", m.d, slots[1::2])):
            for s in columns:
                if m.name in mates:
                    s = cell.slots - 1 - s
                block.pins.append((net, x + s * tech.slot + tech.pitch, y + cell.pins[key].y, True))
        x += cell.slots * tech.slot
    block.pairs = [(p, (origins[p.left] + origins[p.right]) // 2) for p in pairs]
    return block


def _passive(tech, p, cell: Cell):
    left, low, right, high = cell.bounds()
    if cell.info["style"] == "CPLT":
        high += tech.plate.get("clearance", 0)
    block = Row(left=left, right=right, height=high - low, width=cell.slots * tech.slot)
    block.cells.append((p.name, cell, 0, -high))
    if cell.info["style"] == "CMIM":
        block.mim_bottom[p.name] = p.a
    for key, net, slot in (("A", p.a, 0), ("B", p.b, cell.slots - 1)):
        pin = cell.pins[key]
        for s in pin.slots or (slot,):
            block.pins.append((net, s * tech.slot + tech.pitch, snap(pin.y - high, tech.grid), pin.via))
    return block


def _parts(tech, p, aspect):
    if p.kind == "R":
        parts = [resistor(tech, p.value, aspect)]
    elif p.kind == "C":
        parts = capacitors(tech, p.value, aspect)
    else:
        raise ValueError(f"unrecognized passive {p.name}")
    if abs(sum(c.info["drawn"] for c in parts) / p.value - 1) > 0.01:
        raise ValueError(f"{p.name} exceeds 1% nominal tolerance")
    return parts


def _passive_blocks(tech, devices, cells, pairs):
    """Place matched passives as indivisible units, including their access columns."""
    by_name = {p.name: p for p in devices}
    mates = {p.left: p for p in pairs if p.role == "passive"}
    reflected = {p.right for p in mates.values()}
    for p in devices:
        if p.name in reflected:
            continue
        for cell in cells[p.kind, p.value]:
            block = _passive(tech, p, cell)
            if pair := mates.get(p.name):
                partner = by_name[pair.right]
                if pair.reverse_terminals:
                    partner = replace(partner, a=partner.b, b=partner.a)
                other = _passive(tech, partner, cell)
                other.left, other.right = other.width - other.right, other.width - other.left
                other.pins = [(n, other.width - x, y, via) for n, x, y, via in other.pins]
                block = _join((block, other), tech)
                block.pairs.append((pair, block.width // 2))
            yield block


def _passive_groups(circuit, tech, pairs):
    """Keep the same dimensions and fold count for all copies of a passive."""
    groups = defaultdict(list)
    for p in circuit.passives:
        groups[p.kind, p.value].append(p)
    for spec, devices in groups.items():
        options = {}
        for aspect in ASPECTS:
            parts = _parts(tech, devices[0], aspect)
            key = parts[0].name
            if key not in options:
                options[key] = tuple(_passive_blocks(tech, devices, {spec: parts}, pairs))
        yield list(options.values())


def _floorplans(groups, gap):
    """Bounded search over row assignments and passive aspect ratios.

    A state records both row widths and peak heights. Equal footprints need
    only one representative. Place large groups first to establish heights.
    """
    def area(group):
        return min(sum(b.width for b in parts) * parts[0].height for parts in group)

    def score(dims):
        w0, h0, w1, h1 = dims
        return max(w0, w1) * (h0 + h1 + gap)

    plans = {(0, 0, 0, 0): ((), ())}
    for group in sorted(groups, key=area, reverse=True):
        splits = []
        for parts in group:
            total = sum(b.width for b in parts)
            width = 0
            for k in range(len(parts) + 1):
                splits.append((parts, k, width, total - width, parts[0].height))
                if k < len(parts):
                    width += parts[k].width
        next_plans = {}
        for (w0, h0, w1, h1), (bottom, top) in plans.items():
            for parts, k, dw0, dw1, h in splits:
                if not bottom and dw0 < dw1:
                    continue
                dims = (w0 + dw0, max(h0, h) if dw0 else h0,
                        w1 + dw1, max(h1, h) if dw1 else h1)
                if dims not in next_plans:
                    next_plans[dims] = bottom + parts[:k], top + parts[k:]
        plans = {d: next_plans[d] for d in sorted(next_plans, key=score)[:BEAM_WIDTH]}

    # Check both ends of the row, keeping equal-value arrays in schematic
    # order so that their phases line up with the corresponding MOS fingers.
    def reverse_groups(blocks):
        runs = [tuple(run) for _, run in groupby(blocks, key=lambda b: b.cells[0][1].name)]
        return tuple(b for run in reversed(runs) for b in run)

    for rank, (lower, upper) in enumerate(plans.values()):
        if rank == ROUTED_PLANS:
            break
        yield lower, upper
        if rank < REORDERED_PLANS:
            if len(lower) > 1:
                yield reverse_groups(lower), upper
            if len(upper) > 1:
                yield lower, reverse_groups(upper)


def _join(blocks, tech):
    row = Row()
    last_well = None
    for block in blocks:
        x = row.width
        # Tap rings may extend beyond their outer riser slots. Passive slots
        # already include the spacing for their marker and plate layers.
        if row.cells:
            x = max(x, math.ceil((row.right + tech.cell_gap - block.left) / tech.slot) * tech.slot)
        if block.has_well:
            if last_well is not None:
                x = max(x, math.ceil((last_well + tech.isolation.well_space - block.left) / tech.slot) * tech.slot)
            last_well = x + block.right
        row.append(block, x)
    return row


def _outline(bank):
    # A change in landing height contributes the same length to every
    # candidate. Preserve tap-bar membership since it can remove risers.
    body, _, centre = bank.rail or (None, None, None)
    pins = tuple((n, x, via, n == body and y == centre) for n, x, y, via in bank.pins)
    return bank.left, bank.right, bank.height, bank.width, bank.bank, bank.rail, pins


def _banks(devices, tech, pairs, local=False, *, force_adjacent=False, alternating=False):
    groups = defaultdict(list)
    for m in devices:
        groups[m.kind, m.b].append(m)
    # Keep NMOS first on ties, with each pair confined to one body potential.
    constraints = {p.left: p for p in pairs}
    for key in sorted(groups, key=lambda k: k[0]):
        group = groups[key]
        matched = tuple(constraints[m.name] for m in group if m.name in constraints)
        adjacent = (len(group) >= 10 and len(matched) > 1) or any(p.common_centroid for p in matched)
        yield _bank(tech, tuple(group), matched, local and (adjacent or force_adjacent), alternating)


def _array_options(tech, passives, banks, parts, pairs):
    """Compare uniform aspect ratios, uniform heights and a row of large resistors."""
    specs = {(p.kind, p.value): p for p in passives}
    for aspect in (1, 0.5, 2, 0.25, 4):
        yield {k: _parts(tech, p, aspect) for k, p in specs.items()}, None
    if not specs or any(p.kind != "R" for p in passives):
        return
    biggest = max(specs)
    separate = sum((p.kind, p.value) == biggest for p in passives) >= 2 and len(specs) > 1
    for height in (8000, 10000, 12000, 16000, 20000, 26000, 34000, 48000):
        cells = {k: [resistor(tech, p.value, height=height)] for k, p in specs.items()}
        yield cells, None
        if separate:
            # Size the dominant repeated resistance to fill the width of
            # the opposite row, including tap rings and lateral clearances.
            others = []
            count = 0
            for name, group in banks.items():
                others.extend(group)
                for block in _passive_blocks(tech, parts[name], cells, pairs[name]):
                    if block.cells[0][1] is cells[biggest][0]:
                        count += len(block.cells)
                    else:
                        others.append(block)
            limit = _join(others, tech).width // (count * tech.slot) * tech.slot
            if limit:
                yield {**cells, biggest: [resistor(tech, biggest[1], width_limit=limit)]}, biggest


def _array_slices(circuit):
    """Assign each device to one array stage, including local ladder taps."""
    system = circuit.topology in modules()

    def slice_name(name):
        parent = name.rpartition("_")[0]
        if system:
            # Group each numbered selector with its switches and load.
            # Leaf names such as XSEL7_XINV_H0_1 contain several underscores.
            parent = parent.partition("_")[0]
            if path := re.fullmatch(r"X(?:SEL|POWER|LEG|ROUTE|UNIT|TAP|DECISION|EDGE)(\d+)", parent):
                return path[1]
        return parent

    slices = defaultdict(list)
    for m in circuit.mos:
        slices[slice_name(m.name)].append(m)
    # Prefer local connections over common clock, supply, input and bias nets.
    owners = defaultdict(list)
    for name, devices in slices.items():
        for m in devices:
            for net in (m.g, m.s, m.d):
                owners[net].append(name)
    parts = defaultdict(list)
    for p in circuit.passives:
        name = slice_name(p.name)
        if not name:
            candidates = [owners[n] for n in (p.a, p.b) if n in owners and n not in circuit.ports]
            if candidates:
                name = min(candidates, key=len)[0]
        slices.setdefault(name, [])
        parts[name].append(p)

    if circuit.category == "rdac":
        # In-order traversal places each mux between its two subtrees.
        def position(name):
            if node := re.fullmatch(r"XM(\d+)_(\d+)", name):
                level, index = map(int, node.groups())
                return (2 * index + 1) << level
            return 0

        slices = dict(sorted(slices.items(), key=lambda item: position(item[0])))
    return slices, parts


def _array_groups(circuit, tech, common_centroid):
    """Yield whole-array groupings with repeated subcircuits beside their ladder taps."""
    slices, parts = _array_slices(circuit)
    pairs = {n: match(group, parts[n], common_centroid=common_centroid) for n, group in slices.items()}
    banks = {n: list(_banks(group, tech, pairs[n])) for n, group in slices.items()}
    seen = set()
    for cells, separate in _array_options(tech, circuit.passives, banks, parts, pairs):
        key = tuple(group[0].name for group in cells.values()), separate
        if key in seen:
            continue
        seen.add(key)
        if any(abs(sum(c.info["drawn"] for c in group) / value - 1) > .01
               for (_, value), group in cells.items()):
            continue
        sides = [[], []]
        widths = [0, 0]
        for name, group in banks.items():
            blocks = group + list(_passive_blocks(tech, parts[name], cells, pairs[name]))
            for block in sorted(blocks, key=lambda b: -b.width):
                if separate:
                    side = int(block.cells[0][1] is cells[separate][0])
                else:
                    side = int(widths[0] > widths[1])
                sides[side].append(block)
                widths[side] += block.width
        yield tuple(sides[0]), tuple(sides[1])


def _array_plan(circuit, tech, common_centroid):
    options = (route_plan(circuit, tech, lower, upper, tech.pitch, array=True)
               for lower, upper in _array_groups(circuit, tech, common_centroid))
    return min(options, key=lambda plan: _score(plan.rows, plan.channel))


@lru_cache
def _floorplan_constraints():
    return json.loads((CONFIG / "floorplans.json").read_text())


def uses_array(circuit: Circuit) -> bool:
    return circuit.category in ("linearizer", "shunt", "flash", "rdac") or circuit.topology in modules()


def select_plan(circuit: Circuit, tech: Tech, cache=None, *, common_centroid=True, short_wires=False,
                refine_wires=False) -> RoutedPlan:
    """Find a compact layout and retain the groups chosen by any wire refinement."""
    if uses_array(circuit):
        return _array_plan(circuit, tech, common_centroid)
    short_wires = short_wires or refine_wires
    rule = _floorplan_constraints().get(circuit.pdk, {}).get(circuit.topology) if short_wires else None
    if rule and not rule["sizes"].items() <= circuit.sizes.items():
        rule = None
    pairs = match_block(circuit, common_centroid=common_centroid)
    banks = {bank.bank: bank for bank in _banks(circuit.mos, tech, pairs)}
    force_adjacent = bool(rule and rule.get("adjacent_pairs"))
    local = {bank.bank: bank for bank in _banks(circuit.mos, tech, pairs, local=True, force_adjacent=force_adjacent)}
    best = _search(circuit, tech, cache, pairs, banks)
    adjacent = best
    if any(banks[k] is not local[k] for k in banks):
        adjacent = _search(circuit, tech, cache, pairs, local)
        if adjacent[0] < best[0]:
            best = adjacent
    if short_wires:
        if rule:
            return _characterized(circuit, tech, adjacent[3], best[0], rule)
        seed = _shorten(circuit, tech, best)
        if refine_wires:
            seed = _refine(circuit, tech, seed, pairs, banks)
            return refine_banks(circuit, tech, seed)
        return seed
    return RoutedPlan(best[1], best[2], *best[3])


def plan(circuit: Circuit, tech: Tech, cache=None, *, common_centroid=True, short_wires=False, refine_wires=False):
    """Return the placed rows and routing channel for existing layout callers."""
    selected = select_plan(circuit, tech, cache, common_centroid=common_centroid, short_wires=short_wires,
                           refine_wires=refine_wires)
    return selected.rows, selected.channel


def _routed_width(rows, channel):
    """Include the metal beyond access columns at the edges of passive cells."""
    left = min(r.left for r in rows if r.cells)
    right = max(r.right for r in rows if r.cells)
    for x0, x1, _, _ in channel.trunks.values():
        left, right = min(left, x0), max(right, x1)
    return right - left


def _score(rows, channel):
    height = sum(r.height for r in rows if r.cells) + channel.height
    return _routed_width(rows, channel) * height, channel.length


def _swaps(blocks):
    """Move whole tap banks and matched groups, preserving each reflection axis."""
    yield blocks
    for i, j in combinations(range(len(blocks)), 2):
        order = list(blocks)
        order[i], order[j] = order[j], order[i]
        yield tuple(order)


def _plate_choices(circuit, tech, blocks):
    """Offer each whole MIM group in its current and opposite orientation."""
    devices = {p.name: p for p in circuit.passives}
    choices = {}
    for block in blocks:
        name, cell, *_ = block.cells[0]
        if not block.mim_bottom or name in choices:
            continue
        # Split arrays use the same shape and orientation in every occurrence.
        group = [devices[n] for n in block.mim_bottom]
        if block.mim_bottom[name] == group[0].a:
            group = [replace(p, a=p.b, b=p.a) for p in group]
        cells = {("C", group[0].value): [cell]}
        other, = _passive_blocks(tech, group, cells, [pair for pair, _ in block.pairs])
        choices[name] = block, other
    return choices


def _plate_options(circuit, tech, blocks):
    choices = _plate_choices(circuit, tech, blocks)
    for selection in product(*choices.values()):
        yield dict(zip(choices, selection, strict=True))


def _characterized(circuit, tech, seed, compact, rule):
    """Replay a measured placement at the characterized sizes."""
    lower, upper, dx = seed
    dx += rule.get("shift_slots", 0) * tech.slot
    orders = rule.get("bank_order", {})
    if orders.keys() - {b.cells[0][0] for b in lower + upper if b.bank}:
        raise ValueError(f"unknown transistor bank for {circuit.topology}")
    devices = {m.name: m for m in circuit.mos}

    def order(blocks, names, plates):
        by_name = {b.cells[0][0]: b for b in blocks}
        if len(by_name) != len(blocks) or len(names) != len(blocks) or by_name.keys() != set(names):
            raise ValueError(f"floorplan groups changed for {circuit.topology}")
        for name in by_name.keys() & orders.keys():
            by_name[name] = _ordered_bank(tech, by_name[name], devices, orders[name])
        return tuple(plates.get(n, by_name[n]) for n in names)

    for plates in _plate_options(circuit, tech, lower + upper):
        if {n: net for b in plates.values() for n, net in b.mim_bottom.items()} != rule["mim_bottom"]:
            continue
        lo, hi = order(lower, rule["lower"], plates), order(upper, rule["upper"], plates)
        selected = route_plan(circuit, tech, lo, hi, dx, trunk_multipliers=rule.get("trunk_multipliers"))
        area, length = _score(selected.rows, selected.channel)
        if area * 100 > compact[0] * 102 or length > compact[1]:
            raise ValueError(f"floorplan exceeds compact routing limits for {circuit.topology}")
        return selected
    raise ValueError(f"floorplan plate connections changed for {circuit.topology}")


def _shorten(circuit, tech, best):
    """Trade at most 2% of the compact plan's area for shorter routed interconnect."""
    (area, _), rows, channel, (lower, upper, dx) = best

    def cost(plan):
        # On ties, prefer supply connections on the lower, substrate-facing plate.
        signals = sum(n not in ("VSS", "VDD") for r in plan.rows for n in r.mim_bottom.values())
        return plan.channel.length, _score(plan.rows, plan.channel)[0], signals

    def candidates():
        for plates in _plate_options(circuit, tech, lower + upper):
            bottom, top = (tuple(plates.get(b.cells[0][0], b) for b in row) for row in (lower, upper))
            for lo in _swaps(bottom):
                for hi in _swaps(top):
                    yield lo, hi

    selected = RoutedPlan(rows, channel, lower, upper, dx)
    winner = cost(selected)
    for lo, hi in islice(candidates(), WIRE_TRIALS):
        trial = route_plan(circuit, tech, lo, hi, dx)
        score = cost(trial)
        if score[1] * 100 <= area * 102 and score < winner:
            winner, selected = score, trial
    return selected


def _routed_area(plan, tech):
    """Include the exposed wire ends above a single row in the area limit."""
    lower, upper = plan.rows
    if upper.cells:
        return _score(plan.rows, plan.channel)[0]
    # The router reserves no top margin here. A riser can protrude past
    # a narrow last track, including 6 nm on ASAP7 and 5 nm on FreePDK45.
    high = max(y + max(width // 2, tech.riser_end if plan.channel.pins[net] else 0)
               for net, (_, _, y, width) in plan.channel.trunks.items())
    return _routed_width(plan.rows, plan.channel) * (lower.height + high)


def _bank_orders(block):
    """Move individual transistors or adjacent matched pairs as whole units."""
    partners = {pair.left: pair.right for pair, _ in block.pairs}
    mates = set(partners.values())
    current = tuple(name for name, *_ in block.cells[1:])  # Skip the guard ring.
    units = tuple((name, partners[name]) if name in partners else (name,)
                  for name in current if name not in mates)
    for order in _swaps(units):
        names = tuple(name for unit in order for name in unit)
        if names != current:
            yield names


def _ordered_bank(tech, block, devices, names, *, alternating=False):
    """Rebuild the tap, devices and accesses from a permutation of one body bank."""
    if sorted(names) != sorted(name for name, *_ in block.cells[1:]):
        raise ValueError("bank order differs from schematic devices")
    pairs = tuple(pair for pair, _ in block.pairs)
    bank = _bank(tech, tuple(devices[name] for name in names), pairs, True, alternating)
    if tuple(name for name, *_ in bank.cells[1:]) != tuple(names):
        raise ValueError("bank order splits or reverses a matched pair")
    return bank


def refine_banks(circuit, tech, seed):
    """Shorten interconnect within tap banks while protecting differential inputs."""
    if seed.array or seed.route_options or seed.alternating:
        raise ValueError("bank refinement requires a straight general floorplan")
    devices = {m.name: m for m in circuit.mos}
    gates = [(devices[p.left].g, devices[p.right].g) for row in seed.rows for p, _ in row.pairs
             if p.role == "differential" and devices[p.left].g in circuit.ports
             and devices[p.right].g in circuit.ports]
    supplies = {"VDD", "VSS"} & seed.channel.trunks.keys()

    def signals(channel):
        return channel.length - sum(channel.net_length(n) for n in supplies)

    def skew(channel, a, b):
        return abs(channel.net_length(a) - channel.net_length(b))

    limits = [(a, b, skew(seed.channel, a, b)) for a, b in gates]
    area_limit = _routed_area(seed, tech)
    signal_limit = signals(seed.channel)
    selected = seed
    best = seed.channel.length, signal_limit, area_limit
    split = len(seed.lower)

    def candidates(parent):
        blocks = parent.lower + parent.upper
        for i, block in enumerate(blocks):
            if not block.bank:
                continue
            for names in _bank_orders(block):
                changed = _ordered_bank(tech, block, devices, names)
                order = blocks[:i] + (changed,) + blocks[i + 1:]
                yield route_plan(circuit, tech, order[:split], order[split:], parent.offset_nm,
                                 trunk_multipliers=parent.trunk_multipliers, port_sides=parent.port_sides)

    for _ in range(4):
        parent = selected
        for trial in islice(candidates(parent), WIRE_TRIALS // 4):
            channel = trial.channel
            if channel.length > best[0]:
                continue
            cost = channel.length, signals(channel), _routed_area(trial, tech)
            if cost >= best or cost[1] > signal_limit or cost[2] > area_limit:
                continue
            if all(skew(channel, a, b) <= bound for a, b, bound in limits):
                selected, best = trial, cost
        if selected is parent:
            break
    return selected


def _refine(circuit, tech, seed, pairs, nested):
    """Shorten the routed seed without increasing its area or changing device cells."""
    limit = _routed_area(seed, tech)
    alternatives = {}
    for adjacent in _banks(circuit.mos, tech, pairs, local=True, force_adjacent=True):
        original = nested[adjacent.bank]
        if original.cells != adjacent.cells:
            alternatives[adjacent.bank] = original, adjacent

    def orders(plan):
        yield plan.lower, plan.upper
        blocks = plan.lower + plan.upper
        split = len(plan.lower)
        for i, block in enumerate(blocks):
            if block.bank in alternatives:
                a, b = alternatives[block.bank]
                other = b if block.cells == a.cells else a
                changed = blocks[:i] + (other,) + blocks[i + 1:]
                yield changed[:split], changed[split:]
        # All occurrences of a split plate must change together.
        for name, (_, other) in _plate_choices(circuit, tech, blocks).items():
            changed = tuple(other if name in b.mim_bottom else b for b in blocks)
            yield changed[:split], changed[split:]
        for lo in islice(_swaps(plan.lower), 1, None):
            yield lo, plan.upper
        for hi in islice(_swaps(plan.upper), 1, None):
            yield plan.lower, hi

    def candidates(plan):
        # A bank change can tie or lose at the current offset but win after
        # moving the opposite row. Keep its risers on the staggered grid.
        shifts = [0]
        if plan.upper:
            shifts.extend(s for i in range(1, 9) for s in (i, -i))
        for lo, hi in orders(plan):
            for shift in shifts:
                if shift or lo is not plan.lower or hi is not plan.upper:
                    yield route_plan(circuit, tech, lo, hi, plan.offset_nm + shift * tech.slot)

    def choose(selected, trials):
        winner = selected.channel.length, _routed_area(selected, tech)
        for trial in trials:
            area = _routed_area(trial, tech)
            cost = trial.channel.length, area
            if area <= limit and cost < winner:
                selected, winner = trial, cost
        return selected

    selected = seed
    for _ in range(2):
        parent = selected
        selected = choose(parent, islice(candidates(parent), WIRE_TRIALS // 2))
        if selected is parent:
            break

    # The router normally splits sorted ports at one cut. Let one port
    # cross that split while the remaining ports still choose their edges.
    ports = (route_plan(circuit, tech, selected.lower, selected.upper, selected.offset_nm, port_sides={net: side})
             for net in circuit.ports for side in ("west", "east"))
    return choose(selected, ports)


def _rows(lower, upper, dx, tech):
    shifted = Row()
    if upper:
        shifted.append(_join(upper, tech), dx)
    return _join(lower, tech), shifted


def _search(circuit, tech, cache, pairs, banks):
    if cache is not None:
        wide = frozenset(n for m in circuit.mos if m.fingers >= 8 for n in (m.s, m.d))
        key = tech, pairs, tuple(circuit.ports), tuple(circuit.passives), wide, tuple(map(_outline, banks.values()))
        if key in cache:
            lower, upper, dx = cache[key]
            lower, upper = (tuple(banks.get(b.bank, b) for b in blocks) for blocks in (lower, upper))
            rows = _rows(lower, upper, dx, tech)
            channel = route(rows, circuit, tech)
            return _score(rows, channel), rows, channel, (lower, upper, dx)
    groups = [[(bank,)] for bank in banks.values()]
    groups.extend(_passive_groups(circuit, tech, pairs))
    gap = (len(circuit.ports) + 2) * (tech.trunk + tech.space)
    best = None
    for lower, upper in _floorplans(groups, gap):
        bottom, top = _join(lower, tech), _join(upper, tech)
        # Shift the upper row to align edges or centres, keeping all
        # its risers on the opposite parity of the routing grid.
        offsets = [0]
        if top.cells:
            left, right = bottom.left - top.left, bottom.right - top.right
            offsets = [snap(delta - tech.pitch, tech.slot) + tech.pitch
                       for delta in (left, right, (left + right) / 2)]
        for dx in dict.fromkeys(offsets):
            shifted = Row()
            if top.cells:
                shifted.append(top, dx)
            rows = bottom, shifted
            channel = route(rows, circuit, tech)
            cost = _score(rows, channel)
            if best is None or cost < best[0]:
                best = cost, rows, channel, (lower, upper, dx)
    if cache is not None:
        cache[key] = best[3]
    return best
