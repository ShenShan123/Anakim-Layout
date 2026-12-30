"""Place devices in facing rows and route their pins through a central channel."""

from dataclasses import dataclass, field
from datetime import datetime
from math import pi
from pathlib import Path

import gdstk

from anakim_layout.circuit import Circuit
from anakim_layout.devices.geometry import Cell, to_gdstk
from anakim_layout.placement import RoutedPlan, plan, select_plan
from anakim_layout.tech import Tech


def place(circuit: Circuit, tech: Tech):
    """Return the two placed rows in local coordinates."""
    return plan(circuit, tech)[0]


@dataclass
class SweepCache:
    """Reuse floorplan choices and immutable device cells within one sizing batch."""

    plans: dict = field(default_factory=dict)
    devices: dict = field(default_factory=dict)


def _check_grid(cells, grid):
    for cell in cells:
        for polygon in cell.polygons:
            if any(round(v * 1000) % grid for v in polygon.points.flat):
                raise ValueError(f"off-grid polygon in {cell.name}")


def write_gds(circuit: Circuit, tech: Tech, path: Path, *, cache: SweepCache | None = None,
              common_centroid=True, short_wires=False, refine_wires=False) -> dict:
    """Select a routed plan and emit its GDS, reusing sweep caches when supplied."""
    if tech.name != circuit.pdk:
        raise ValueError("circuit and layout processes differ")
    selected = select_plan(circuit, tech, cache.plans if cache else None, common_centroid=common_centroid,
                           short_wires=short_wires, refine_wires=refine_wires)
    return emit_gds(circuit, tech, path, selected, cache=cache)


def emit_gds(circuit: Circuit, tech: Tech, path: Path, selected: RoutedPlan, *,
             cache: SweepCache | None = None) -> dict:
    """Emit an already routed plan in 1 nm database units without selecting a floorplan."""
    if tech.name != circuit.pdk:
        raise ValueError("circuit and layout processes differ")
    rows, channel = selected.rows, selected.channel
    wires = Cell(circuit.topology.upper(), 0)
    channel.draw(wires, tech)
    labels = channel.labels
    gap = channel.height

    library = {}
    top = to_gdstk(wires, library)
    _check_grid([top], tech.grid)

    def device(cell):
        if cell.name not in library:
            # Include array dependencies in the original traversal order.
            key = tech, cell.name
            if cache and key in cache.devices and cache.devices[key][0] is cell:
                parts = cache.devices[key][1]
            else:
                parts = {}
                to_gdstk(cell, parts)
                _check_grid(parts.values(), tech.grid)
                if cache:
                    cache.devices[key] = cell, parts
            for name, part in parts.items():
                library.setdefault(name, part)
        return library[cell.name]

    layer, texttype = tech.layers["label"]
    for name, (x, y) in labels.items():
        top.add(gdstk.Label(name, (x / 1000, y / 1000), layer=layer, texttype=texttype))
    instances, symmetry = [], []
    for index, row in enumerate(rows):
        mates = {pair.right for pair, _ in row.pairs}
        for pair, axis in row.pairs:
            symmetry.append(dict(left=pair.left, right=pair.right, role=pair.role, axis_nm=axis))
            if pair.common_centroid:
                symmetry[-1]["pattern"] = "ABBA/BAAB" if selected.alternating else "ABBA"
        for name, cell, x, y in row.cells:
            y = gap - y if index else y
            # GDS reflects across x before rotating. A half turn plus
            # that reflection reverses x while preserving the row's y.
            flip = name in mates
            if flip:
                x += cell.slots * tech.slot
            reflected = bool(index) ^ flip
            top.add(gdstk.Reference(device(cell), (x / 1000, y / 1000),
                                    x_reflection=reflected, rotation=pi if flip else 0))
            instances.append(dict(name=name, cell=cell.name, x_nm=x, y_nm=y, mirrored=reflected,
                                  rotation_deg=180 if flip else 0, **cell.info))
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    lib.add(*library.values())
    lib.write_gds(str(path), timestamp=datetime(2000, 1, 1))
    bounds = top.bounding_box()
    (x0, y0), (x1, y1) = bounds
    width, height = round((x1 - x0) * 1000), round((y1 - y0) * 1000)
    return dict(bounds_um=bounds, width_nm=width, height_nm=height, area_um2=width * height / 1e6,
                routing_length_nm=channel.length, mim_bottom={k: v for r in rows for k, v in r.mim_bottom.items()},
                routing_tracks=channel.tracks, channel_nm=gap, ports_nm=labels, instances=instances,
                symmetry_pairs=symmetry)
