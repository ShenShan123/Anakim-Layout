"""Place devices in facing rows and route their pins through a central channel."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import gdstk

from anakim_layout.circuit import Circuit
from anakim_layout.devices.geometry import Cell, snap, to_gdstk
from anakim_layout.devices.mos import guard_ring, transistor
from anakim_layout.devices.passives import capacitors, resistor
from anakim_layout.tech import Tech


@dataclass
class Row:
    """Local coordinates face north. y=0 is the edge nearest the routing channel."""

    tech: Tech
    x: int
    cells: list = field(default_factory=list)
    pins: list = field(default_factory=list)

    def add(self, cell, name, nets, columns, y=None):
        if y is None:
            y = -cell.bounds()[3]
        self.cells.append((name, cell, self.x, y))
        for key, slots in columns.items():
            pin = cell.pins[key]
            for s in slots:
                x = self.x + s * self.tech.slot + self.tech.pitch
                self.pins.append((nets[key], x, snap(y + pin.y, self.tech.grid), pin.slots is None))
        self.x += cell.slots * self.tech.slot

    def mos_bank(self, devices, well):
        if not devices:
            return
        t = self.tech
        body = "VDD" if well else "VSS"
        cells = [transistor(t, m.kind, m.width, m.fingers) for m in devices]
        height = max(max(abs(c.bounds()[1]), c.bounds()[3]) for c in cells) + t.row_gap
        width = (sum(c.slots for c in cells) + 2) * t.slot
        ring = guard_ring(t, width, 2 * height, well)
        y = -ring.bounds()[3]
        self.cells.append((body + "_TAP", ring, self.x, y))
        for x in (self.x + t.pitch, self.x + width - t.pitch):
            self.pins.append((body, x, y + snap(ring.pins["N"].y, t.grid), True))
        self.x += t.slot
        for m, cell in zip(devices, cells, strict=True):
            if m.b != body:
                raise ValueError(f"{m.name} requires an isolated body")
            # Multiple source/drain connections distribute current in wide switches.
            n = min((cell.slots - 1) // 2, (m.fingers + 3) // 4)
            slots = [round(i * (cell.slots - 1) / (2 * n)) for i in range(2 * n + 1)]
            gate = slots.pop(n)
            self.add(cell, m.name, dict(S=m.s, G=m.g, D=m.d),
                     dict(S=slots[::2], G=[gate], D=slots[1::2]), y=y + height)
        # Reserve the last tap column and keep passives outside the well.
        self.x += 3 * t.slot


def place(circuit: Circuit, tech: Tech):
    """Stagger the two rows by half a slot, so all risers use distinct columns."""
    bottom, top = Row(tech, 0), Row(tech, tech.pitch)
    for row, kind in ((bottom, "nmos"), (top, "pmos")):
        row.mos_bank([m for m in circuit.mos if m.kind == kind], kind == "pmos")
    blocks = []
    for p in circuit.passives:
        if p.kind == "R":
            parts = [resistor(tech, p.value)]
        elif p.kind == "C":
            parts = capacitors(tech, p.value)
        else:
            raise ValueError(f"unrecognized passive {p.name}")
        if abs(sum(c.info["drawn"] for c in parts) / p.value - 1) > 0.01:
            raise ValueError(f"{p.name} exceeds 1% nominal tolerance")
        blocks.extend((p, cell) for cell in parts)
    for p, cell in sorted(blocks, key=lambda pair: -pair[1].slots):
        row = min((bottom, top), key=lambda r: r.x)
        row.add(cell, p.name, dict(A=p.a, B=p.b),
                dict(A=cell.pins["A"].slots or [0], B=cell.pins["B"].slots or [cell.slots - 1]))
    return bottom, top


def write_gds(circuit: Circuit, tech: Tech, path: Path) -> dict:
    """Write a hierarchical GDS in 1 nm database units. All geometry is on the process grid."""
    if tech.name != circuit.pdk:
        raise ValueError("circuit and layout processes differ")
    rows = place(circuit, tech)
    wires = Cell(circuit.topology.upper(), 0)
    pins = defaultdict(list)
    for index, row in enumerate(rows):
        for net, x, y, via in row.pins:
            pins[net].append((index, x, y, via))
    if missing := set(circuit.ports) - pins.keys():
        raise ValueError(f"unconnected ports {missing}")
    wide = {"VDD", "VSS"} | {net for m in circuit.mos if m.fingers >= 8 for net in (m.s, m.d)}
    tracks = {}
    cursor = 800
    for net in sorted(pins, key=lambda k: (k != "VSS", k == "VDD", k)):
        width = tech.trunk * (2 if net in wide else 1)
        tracks[net] = cursor + width // 2, width
        cursor += width + tech.space
    gap = cursor - tech.space + 800
    via_half = tech.cut["via2"][0] // 2
    half = tech.riser // 2
    labels = {}
    for net, ends in pins.items():
        y, width = tracks[net]
        xs = [e[1] for e in ends]
        left, right = min(xs) - tech.riser_end, max(xs) + tech.riser_end
        if net in circuit.ports:
            left = -2 * tech.slot
            labels[net] = (left + tech.pitch, y)
        wires.rect(tech.layers["met2"], left, y - width // 2, right, y + width // 2)
        for index, x, py, via in ends:
            landing = gap - py if index else py
            wires.rect(tech.layers["met3"], x - half, min(y, landing) - tech.riser_end,
                       x + half, max(y, landing) + tech.riser_end)
            for cy in ([y, landing] if via else [y]):
                wires.rect(tech.layers["via2"], x - via_half, cy - via_half, x + via_half, cy + via_half)

    library = {}
    top = to_gdstk(wires, library)
    layer, texttype = tech.layers["label"]
    for name, (x, y) in labels.items():
        top.add(gdstk.Label(name, (x / 1000, y / 1000), layer=layer, texttype=texttype))
    instances = []
    for index, row in enumerate(rows):
        for name, cell, x, y in row.cells:
            y = gap - y if index else y
            top.add(gdstk.Reference(to_gdstk(cell, library), (x / 1000, y / 1000), x_reflection=bool(index)))
            instances.append(dict(name=name, cell=cell.name, x_nm=x, y_nm=y, mirrored=bool(index), **cell.info))
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    lib.add(*library.values())
    for cell in library.values():
        for polygon in cell.polygons:
            if any(round(v * 1000) % tech.grid for v in polygon.points.flat):
                raise ValueError(f"off-grid polygon in {cell.name}")
    lib.write_gds(str(path), timestamp=datetime(2000, 1, 1))
    return dict(bounds_um=top.bounding_box(), ports_nm=labels, instances=instances)
