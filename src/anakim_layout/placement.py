"""Generate compact two-row floorplans, then compare their routed bounding boxes."""

from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import groupby
import math

from anakim_layout.circuit import Circuit
from anakim_layout.devices.geometry import Cell, snap
from anakim_layout.devices.mos import guard_ring, transistor
from anakim_layout.devices.passives import capacitors, resistor
from anakim_layout.routing import route
from anakim_layout.tech import Tech

# Targets are width / height. Tall passives can fill the row opposite a
# much shallower bank of switches. Evaluate the square option first on ties.
ASPECTS = (1, 0.75, 1.5, 0.5, 2, 1 / 3, 3, 0.25, 4, 1 / 6, 6, 1 / 8)
BEAM_WIDTH = 512
ROUTED_PLANS = 32
REORDERED_PLANS = 8


@dataclass
class Row:
    """Local coordinates face north. y=0 is the edge nearest the channel."""

    cells: list = field(default_factory=list)
    pins: list = field(default_factory=list)
    left: int = 0
    right: int = 0
    height: int = 0
    width: int = 0  # Reserved placement width, including lateral clearance
    rail: tuple | None = None  # Body net, inner edge and centre of an unobstructed tap bar

    def append(self, block, x):
        self.rail = None if self.cells else block.rail
        if not self.cells:
            self.left = x + block.left
        self.cells.extend((name, cell, px + x, y) for name, cell, px, y in block.cells)
        self.pins.extend((net, px + x, y, via) for net, px, y, via in block.pins)
        self.right = x + block.right
        self.height = max(self.height, block.height)
        self.width = x + block.width


@lru_cache(maxsize=1024)
def _bank(tech, devices, well):
    """Leave one riser on each end of the bank for the shared body tap."""
    body = "VDD" if well else "VSS"
    cells = [transistor(tech, m.kind, m.width, m.fingers) for m in devices]
    bounds = [c.bounds() for c in cells]
    below = tech.row_gap - min(b[1] for b in bounds)
    above = tech.row_gap + max(b[3] for b in bounds)
    width = (sum(c.slots for c in cells) + 1) * tech.slot
    ring = guard_ring(tech, width, math.ceil((above + below) / (2 * tech.grid)) * 2 * tech.grid, well)
    left, low, right, high = ring.bounds()
    block = Row(left=tech.pitch + left, right=tech.pitch + right, height=high - low, width=width + tech.slot)
    block.rail = body, ring.pins["N"].y0 - high, ring.pins["N"].y - high
    block.cells.append((body + "_TAP", ring, tech.pitch, -high))
    for x in (tech.pitch, width + tech.pitch):
        block.pins.append((body, x, ring.pins["N"].y - high, True))
    x = tech.slot
    for m, cell in zip(devices, cells, strict=True):
        if m.b != body:
            raise ValueError(f"{m.name} requires an isolated body")
        y = below - high
        block.cells.append((m.name, cell, x, y))
        # Multiple source/drain connections distribute current in wide switches.
        count = min((cell.slots - 1) // 2, (m.fingers + 3) // 4)
        slots = [round(i * (cell.slots - 1) / (2 * count)) for i in range(2 * count + 1)]
        gate = slots.pop(count)
        for key, net, columns in (("S", m.s, slots[::2]), ("G", m.g, [gate]), ("D", m.d, slots[1::2])):
            for s in columns:
                block.pins.append((net, x + s * tech.slot + tech.pitch, y + cell.pins[key].y, True))
        x += cell.slots * tech.slot
    return block


def _passive(tech, p, cell: Cell):
    left, low, right, high = cell.bounds()
    block = Row(left=left, right=right, height=high - low, width=cell.slots * tech.slot)
    block.cells.append((p.name, cell, 0, -high))
    for key, net, slot in (("A", p.a, 0), ("B", p.b, cell.slots - 1)):
        pin = cell.pins[key]
        for s in pin.slots or (slot,):
            block.pins.append((net, s * tech.slot + tech.pitch, snap(pin.y - high, tech.grid), pin.slots is None))
    return block


def _passive_groups(circuit, tech):
    """Keep the same dimensions and fold count for all copies of a passive."""
    groups = defaultdict(list)
    for p in circuit.passives:
        groups[p.kind, p.value].append(p)
    for (kind, value), devices in groups.items():
        options = {}
        for aspect in ASPECTS:
            if kind == "R":
                parts = [resistor(tech, value, aspect)]
            elif kind == "C":
                parts = capacitors(tech, value, aspect)
            else:
                raise ValueError(f"unrecognized passive {devices[0].name}")
            if abs(sum(c.info["drawn"] for c in parts) / value - 1) > 0.01:
                raise ValueError(f"{devices[0].name} exceeds 1% nominal tolerance")
            key = parts[0].name
            if key not in options:
                options[key] = tuple(_passive(tech, p, c) for p in devices for c in parts)
        yield list(options.values())


def _floorplans(groups, gap):
    """Bounded search over row assignments and passive aspect ratios.

    A state records both row widths and peak heights. Equal footprints need
    only one representative. Place large groups first to establish heights.
    """
    def area(group):
        return min(len(parts) * parts[0].width * parts[0].height for parts in group)

    def score(dims):
        w0, h0, w1, h1 = dims
        return max(w0, w1) * (h0 + h1 + gap)

    plans = {(0, 0, 0, 0): ((), ())}
    for group in sorted(groups, key=area, reverse=True):
        next_plans = {}
        for (w0, h0, w1, h1), (bottom, top) in plans.items():
            for parts in group:
                n = len(parts)
                w, h = parts[0].width, parts[0].height
                # Reflection of the whole floorplan is redundant.
                for k in range(0 if bottom else (n + 1) // 2, n + 1):
                    dims = (w0 + k * w, max(h0, h) if k else h0,
                            w1 + (n - k) * w, max(h1, h) if k < n else h1)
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
    for block in blocks:
        x = row.width
        # Tap rings may extend beyond their outer riser slots. Passive slots
        # already include the spacing for their marker and plate layers.
        if row.cells:
            x = max(x, math.ceil((row.right + tech.cell_gap - block.left) / tech.slot) * tech.slot)
        row.append(block, x)
    return row


def _outline(bank):
    # A change in landing height contributes the same length to every
    # candidate. Preserve tap-bar membership since it can remove risers.
    body, _, centre = bank.rail
    pins = tuple((n, x, via, n == body and y == centre) for n, x, y, via in bank.pins)
    return bank.left, bank.right, bank.height, bank.width, bank.rail, pins


def plan(circuit: Circuit, tech: Tech, cache=None):
    """Score routed candidates by area, breaking ties by wire length."""
    banks = {}
    for kind in ("nmos", "pmos"):
        devices = tuple(m for m in circuit.mos if m.kind == kind)
        if devices:
            bank = _bank(tech, devices, kind == "pmos")
            banks[bank.rail] = bank
    if cache is not None:
        wide = frozenset(n for m in circuit.mos if m.fingers >= 8 for n in (m.s, m.d))
        key = tech, tuple(circuit.ports), tuple(circuit.passives), wide, tuple(map(_outline, banks.values()))
        if key in cache:
            lower, upper, dx = cache[key]
            bottom, top = (_join((banks.get(b.rail, b) for b in blocks), tech) for blocks in (lower, upper))
            shifted = Row()
            if top.cells:
                shifted.append(top, dx)
            rows = bottom, shifted
            return rows, route(rows, circuit, tech)
    groups = [[(bank,)] for bank in banks.values()]
    groups.extend(_passive_groups(circuit, tech))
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
            width = bottom.right - bottom.left
            if top.cells:
                width = max(bottom.right, shifted.right) - min(bottom.left, shifted.left)
            height = bottom.height + top.height + channel.height
            cost = width * height, channel.length
            if best is None or cost < best[0]:
                best = cost, rows, channel, (lower, upper, dx)
    if cache is not None:
        cache[key] = best[3]
    return best[1], best[2]
