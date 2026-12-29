"""Aligned SVG views and point queries on the generated GDS, in top-cell nm."""

import argparse
from dataclasses import dataclass, field
from hashlib import sha256
from html import escape
import json
from pathlib import Path

import gdstk

from anakim_layout.tech import TECHS, Tech


_COLORS = {
    "diff": "#509a74", "tap": "#39a791", "poly": "#cb4a62", "fin": "#8693b2",
    "met1": "#658e90", "met2": "#225581", "met3": "#e99536", "met4": "#803aa0",
    "met5": "#229b88", "contact": "#172738", "via1": "#4dd8dd", "via2": "#ffffff",
    "via3": "#ffd855", "via4": "#cf669c",
}


def _legend(tech, layers):
    # Some processes share a mask between diffusion and taps. Labels are
    # separate GDS text objects even when their layer matches a conductor.
    masks = {k: v for k, v in tech.layers.items() if k != "label"}
    masks["marker"] = tech.marker
    if layers is None:
        canonical = {}
        for name, spec in masks.items():
            canonical.setdefault(spec, name)
        layers = list(canonical.values())
    if not isinstance(layers, (list, tuple)) or not layers:
        raise ValueError("expected a nonempty list of polygon layers")
    if any(not isinstance(k, str) or k not in masks for k in layers):
        raise ValueError("unknown polygon layer")
    if len({masks[k] for k in layers}) != len(layers):
        raise ValueError("duplicate GDS layer")
    # Paint the cuts last so crossings and contacts remain distinguishable.
    return {name: dict(gds=list(spec), color=_COLORS.get(name, "#9097b4"),
                       opacity=1 if name in tech.cut else .83 if name.startswith("met") else .5)
            for name, spec in sorted(masks.items(), key=lambda item: item[0] in tech.cut)
            if name in layers}


def _bounds(box):
    return [round(v) for corner in box for v in corner]


def _shapes(top, legend, viewport, channel_only):
    """Use GDS transformations, including rotations, reflections and arrays."""
    left, bottom, right, top_y = viewport
    names = {tuple(style["gds"]): name for name, style in legend.items()}
    result = {name: [] for name in legend}

    def visible(box):
        x0, y0, x1, y1 = _bounds(box)
        return x1 >= left and x0 <= right and y1 >= bottom and y0 <= top_y

    def collect(polygons, cell, instance):
        for index, polygon in enumerate(polygons):
            name = names.get((polygon.layer, polygon.datatype))
            if name is None or not visible(polygon.bounding_box()):
                continue
            # Remove floating-point noise from half turns. Reject any actual
            # nonintegral vertex instead of changing the geometry seen by a query.
            points = polygon.points
            rounded = points.round()
            if (abs(points - rounded) > 1e-5).any():
                raise ValueError("GDS shape is off the integer nm grid")
            prefix = "top" if instance is None else f"ref{instance}"
            result[name].append((f"{prefix}-p{index}", cell, instance, gdstk.Polygon(rounded)))

    collect(top.get_polygons(depth=0), top.name, None)
    if channel_only:
        return result
    for index, ref in enumerate(top.references):
        box = ref.bounding_box()
        if box is not None and visible(box):
            collect(ref.get_polygons(), ref.cell_name, index)
    return result


@dataclass
class View:
    """Pixel coordinates start at the upper left edge, with y increasing down."""

    metadata: dict
    svg: str
    _masks: dict = field(repr=False)

    def pixel_to_nm(self, x, y):
        (step, _, left), (_, _, top) = self.metadata["pixel_to_nm"]
        # Keep a round trip through a nonintegral pixel scale on a polygon edge.
        return round(left + step * x, 8), round(top - step * y, 8)

    def nm_to_pixel(self, x, y):
        (step, _, left), (_, _, top) = self.metadata["pixel_to_nm"]
        return (x - left) / step, (top - y) / step

    def at_pixel(self, x, y):
        return self.at_nm(*self.pixel_to_nm(x, y))

    def at_nm(self, x, y):
        """All polygon hits, including boundaries. Overlap does not establish connectivity."""
        left, bottom, right, top = self.metadata["viewport_nm"]
        if not left <= x <= right or not bottom <= y <= top:
            raise ValueError("point outside view")
        return [dict(id=key, layer=layer, cell=cell, instance_index=index,
                     bounds_nm=_bounds(poly.bounding_box()), points_nm=poly.points.astype(int).tolist())
                for layer, shapes in self._masks.items() for key, cell, index, poly in shapes
                if poly.contain((x, y))]


def render(gds: Path, tech: Tech, *, candidate: str | None = None, viewport_nm=None,
           layers=None, width_px=900, channel_only=False) -> View:
    """Render masks in [left, bottom, right, top] nm or a full-cell overview.

    Pass the same explicit viewport and width for aligned comparisons. A final
    fractional row of pixels is padded at the bottom to preserve uniform scale.
    For a large array overview, channel_only omits all device references.
    """
    if candidate is not None and (not isinstance(candidate, str) or not candidate):
        raise ValueError("invalid candidate ID")
    if type(width_px) is not int or width_px <= 0:
        raise ValueError("expected a positive integer pixel width")
    legend = _legend(tech, layers)
    digest = sha256(Path(gds).read_bytes()).hexdigest()
    library = gdstk.read_gds(gds, unit=1e-9)
    if sha256(Path(gds).read_bytes()).hexdigest() != digest:
        raise ValueError("GDS changed during readback")
    if library.layers_and_datatypes() - set(tech.layers.values()) - {tech.marker}:
        raise ValueError(f"GDS contains layers outside {tech.name}")
    top, = library.top_level()
    bounds = top.bounding_box()
    if library.precision != 1e-9 or bounds is None:
        raise ValueError("expected a nonempty layout with 1 nm database units")
    if viewport_nm is None:
        viewport_nm = _bounds(bounds)
    if (not isinstance(viewport_nm, (list, tuple)) or len(viewport_nm) != 4
            or any(type(d) is not int for d in viewport_nm)):
        raise ValueError("expected four integer viewport coordinates in nm")
    left, bottom, right, top_y = viewport_nm
    width, height = right - left, top_y - bottom
    if min(width, height) <= 0:
        raise ValueError("empty or reversed viewport")
    height_px = (height * width_px + width - 1) // width
    step = width / width_px
    info = dict(renderer_version=1, stage="gds_readback", candidate=candidate or digest, pdk=tech.name,
                top=top.name, gds_sha256=digest,
                units="nm", viewport_nm=list(viewport_nm), width_px=width_px, height_px=height_px,
                pixel_to_nm=[[step, 0, left], [0, -step, top_y]], layers=list(legend), legend=legend)
    if channel_only:
        info["scope"] = "top_cell_polygons"
    info["id"] = sha256(json.dumps(info, sort_keys=True).encode()).hexdigest()
    masks = _shapes(top, legend, viewport_nm, channel_only)
    rect = f'x="{left}" y="{bottom}" width="{width}" height="{height}"'
    lines = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width_px}" height="{height_px}" '
             f'viewBox="{left} {-top_y} {width} {height}" preserveAspectRatio="xMinYMin meet">',
             f'<metadata>{escape(json.dumps(info, sort_keys=True))}</metadata>',
             f'<defs><clipPath id="window"><rect {rect}/></clipPath></defs>',
             '<g transform="scale(1 -1)" clip-path="url(#window)">',
             f'<rect {rect} fill="#e6eff5"/>']
    for name, shapes in masks.items():
        style = legend[name]
        lines.append(f'<g id="{name}" fill="{style["color"]}" opacity="{style["opacity"]}">')
        for key, _, _, poly in shapes:
            points = " ".join(f"{int(x)},{int(y)}" for x, y in poly.points)
            lines.append(f'<polygon id="{key}" points="{points}"/>')
        lines.append("</g>")
    lines.extend(["</g>", "</svg>"])
    return View(info, "\n".join(lines), masks)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gds", type=Path)
    parser.add_argument("--pdk", required=True, choices=TECHS)
    parser.add_argument("--candidate", help="candidate ID, defaults to the GDS SHA-256")
    parser.add_argument("--viewport-nm", type=int, nargs=4, metavar=("LEFT", "BOTTOM", "RIGHT", "TOP"))
    parser.add_argument("--layers", nargs="+", help="polygon layer names, default all")
    parser.add_argument("--width-px", type=int, default=900)
    parser.add_argument("--point-nm", type=int, nargs=2, action="append", default=[], metavar=("X", "Y"))
    parser.add_argument("--out", type=Path, required=True, help="output directory for view.svg and view.json")
    args = parser.parse_args(argv)
    try:
        view = render(args.gds, TECHS[args.pdk], candidate=args.candidate, viewport_nm=args.viewport_nm,
                      layers=args.layers, width_px=args.width_px)
        queries = [dict(point_nm=point, hits=view.at_nm(*point)) for point in args.point_nm]
        report = json.dumps(dict(view.metadata, queries=queries), indent=2)
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "view.svg").write_text(view.svg)
        (args.out / "view.json").write_text(report + "\n")
    except (OSError, RuntimeError, ValueError) as error:
        parser.error(str(error))
    print(report)


if __name__ == "__main__":
    main()
