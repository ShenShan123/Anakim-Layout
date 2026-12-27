"""Geometry on the router slot grid. Convert nm to micrometres only at GDS export."""

from dataclasses import dataclass, field

import gdstk

from anakim_layout.tech import Tech


@dataclass
class Pin:
    """An access bar. Metal 2 needs a via to the riser, metal 3 connects directly."""

    y0: int
    y1: int
    slots: tuple | None = None  # None for a bar
    via: bool = True

    @property
    def y(self) -> int:
        return (self.y0 + self.y1) // 2


@dataclass
class Cell:
    name: str
    slots: int
    shapes: list = field(default_factory=list)  # (layer, [(x, y), ...])
    arrays: list = field(default_factory=list)  # (Cell, x, y, columns, rows, dx, dy)
    pins: dict = field(default_factory=dict)
    info: dict = field(default_factory=dict)

    def rect(self, layer, x0, y0, x1, y1):
        if x1 <= x0 or y1 <= y0:
            raise ValueError(f"{self.name}: empty rectangle on {layer}")
        self.shapes.append((layer, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]))

    def cuts(self, tech: Tech, layer: str, x0, y0, x1, y1, margin=0, pitch=None):
        """Fill a region with a centred cut array."""
        size, space = tech.cut[layer]
        pitch = pitch or size + space
        out = []
        for low, high in ((x0 + margin, x1 - margin), (y0 + margin, y1 - margin)):
            n = (high - low - size) // pitch + 1
            if n < 1:
                raise ValueError(f"{self.name}: no room for {layer}")
            start = snap(low + (high - low - size - (n - 1) * pitch) / 2, tech.grid)
            out.append([start + i * pitch for i in range(n)])
        for x in out[0]:
            for y in out[1]:
                self.rect(tech.layers[layer], x, y, x + size, y + size)

    def bounds(self):
        xs = [p[0] for _, pts in self.shapes for p in pts]
        ys = [p[1] for _, pts in self.shapes for p in pts]
        for cell, x, y, nx, ny, dx, dy in self.arrays:
            a, b, c, d = cell.bounds()
            xs += [x + a, x + c + (nx - 1) * dx]
            ys += [y + b, y + d + (ny - 1) * dy]
        return min(xs), min(ys), max(xs), max(ys)


def snap(value: float, grid: int) -> int:
    return round(value / grid) * grid


def to_gdstk(cell: Cell, library: dict) -> gdstk.Cell:
    """Convert to gdstk in um, reusing cells that appear more than once."""
    if cell.name in library:
        return library[cell.name]
    out = library[cell.name] = gdstk.Cell(cell.name)
    for layer, points in cell.shapes:
        out.add(gdstk.Polygon([(x / 1000, y / 1000) for x, y in points], layer=layer[0], datatype=layer[1]))
    for child, x, y, nx, ny, dx, dy in cell.arrays:
        out.add(gdstk.Reference(to_gdstk(child, library), (x / 1000, y / 1000), columns=nx, rows=ny,
                                spacing=(dx / 1000, dy / 1000)))
    return out
