"""Ground agent observations in immutable plans, GDS masks and simulator output.

All media payloads are self-contained SVG strings. Only the plan-view images
have an invertible pixel transform. Projected views identify the underlying
masks by the same IDs as the corresponding plan view.
"""

from base64 import b64encode
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from html import escape
import json
from math import ceil, floor, hypot, isfinite
from pathlib import Path

import gdstk

from anakim_layout import views as masks
from anakim_layout.devices.geometry import Cell
from anakim_layout.routing import Channel
from anakim_layout.tech import Tech
from . import connectivity as wiring, interface


@dataclass(frozen=True)
class Frame:
    candidate: str
    gds: Path
    tech: Tech
    plan: dict
    geometry: dict


def _bounds(box):
    return [round(v) for point in box for v in point]


def _union(boxes):
    left, bottom, right, top = zip(*boxes)
    return [min(left), min(bottom), max(right), max(top)]


def _pad(box, margin):
    a, b, c, d = box
    return [a - margin, b - margin, c + margin, d + margin]


def _distance(a, b):
    return hypot(max(0, b[0] - a[2], a[0] - b[2]), max(0, b[1] - a[3], a[1] - b[3]))


def _coordinates(point, count, *, pixels=False):
    valid = (int, float) if pixels else (int,)
    if (not isinstance(point, (list, tuple)) or len(point) != count
            or any(type(x) not in valid or not -2**32 < x < 2**32 for x in point)):
        raise ValueError(f"expected {count} finite pixel coordinates" if pixels
                         else f"expected {count} integer coordinates in nm")


def _validate_camera(box, width_px, tech, layers):
    _coordinates(box, 4)
    width, height = box[2]-box[0], box[3]-box[1]
    if min(width, height) <= 0:
        raise ValueError("empty or reversed viewport")
    if height * width_px > 65536 * width:
        raise ValueError("use a wider viewport or smaller pixel width")
    masks._legend(tech, layers)


def _attachment(metadata, svg):
    info = dict(metadata, renderer_version=2, mime="image/svg+xml")
    info.pop("id", None)
    info["id"] = sha256(json.dumps(info, sort_keys=True, allow_nan=False).encode()).hexdigest()
    data = f'<metadata>{escape(json.dumps(info, sort_keys=True))}</metadata>'
    if "<metadata>" in svg:
        svg = svg.partition("<metadata>")[0] + data + svg.partition("</metadata>")[2]
    else:
        start = svg.index(">") + 1
        svg = svg[:start] + data + svg[start:]
    return dict(info, data=svg)


def _svg(width, height, content):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" font-family="sans-serif" font-size="13" fill="#1d3348">'
            f'<rect width="100%" height="100%" fill="#f4f8fc"/>' + "".join(content) + "</svg>")


def _channel_names(top, tech, route):
    """Join by exact shape. JSON serialization can change iteration order."""
    expected = defaultdict(list)
    for net, trunk in route["trunks_nm"].items():
        cell = Cell("routes", 0)
        channel = Channel(route["height_nm"], route["tracks"], route["ports_nm"], {net: trunk},
                          route["pins_nm"], route["length_nm"], route.get("detail", {}))
        channel.draw(cell, tech)
        for layer, points in cell.shapes:
            expected[layer, tuple(sorted(points))].append(net)
    names = {}
    for i, polygon in enumerate(top.get_polygons(depth=0)):
        key = (polygon.layer, polygon.datatype), tuple(sorted(map(tuple, polygon.points.round().astype(int))))
        if len(set(expected[key])) != 1:
            raise ValueError("ambiguous or unmatched GDS channel shape")
        names[f"top-p{i}"] = expected[key].pop()
    if any(expected.values()):
        raise ValueError("missing GDS channel shape")
    return names


class Scene:
    def __init__(self, frame):
        self.frame = frame
        self.sha = sha256(frame.gds.read_bytes()).hexdigest()
        geom, plan = frame.geometry, frame.plan
        if (self.sha != plan["gds_sha256"] or self.sha != geom.get("gds_sha256", self.sha)
                or plan["inputs"]["pdk"] != frame.tech.name):
            raise ValueError("stale GDS or inconsistent process")
        top, = gdstk.read_gds(frame.gds, unit=1e-9).top_level()
        self.bounds = _bounds(top.bounding_box())
        self.route = plan["routing"]
        self.nets = _channel_names(top, frame.tech, self.route)
        self.refs, self.groups = [], {}
        self.top = top
        self._pairs = {}
        references = top.references
        for row in ("lower", "upper"):
            for g in plan["placement"][row]:
                boxes = []
                for name, cell in zip(g["members"], g["cells"], strict=True):
                    i = len(self.refs)
                    ref, spec = references[i], geom["instances"][i]
                    if (name != spec["name"] or cell != ref.cell_name or cell != spec["cell"]
                            or tuple(round(x) for x in ref.origin) != (spec["x_nm"], spec["y_nm"])):
                        raise ValueError("GDS references differ from saved plan")
                    box = _bounds(ref.bounding_box())
                    boxes.append(box)
                    self.refs.append(dict(group=g["id"], member=name, bounds_nm=box))
                bounds = _union(boxes)
                axes = [p for p in geom["symmetry_pairs"]
                        if p["left"] in g["members"] and p["right"] in g["members"]
                        and bounds[0] <= p["axis_nm"] <= bounds[2]]
                self.groups[g["id"]] = dict(id=g["id"], row=row, members=g["members"],
                                            bounds_nm=bounds, axes=axes)
        if len(self.refs) != len(references) or len(self.refs) != len(geom["instances"]):
            raise ValueError("missing instance in plan")
        self.large = len(self.refs) > 100

    def pair_measurements(self, group):
        """Measure complete pairs in top-cell coordinates, independent of the camera."""
        if group in self._pairs:
            return self._pairs[group]
        refs = {r["member"]: (i, r["bounds_nm"]) for i, r in enumerate(self.refs) if r["group"] == group}
        references = self.top.references
        tech = self.frame.tech

        def polygons(obj, name):
            layer, datatype = tech.layers[name]
            return obj.get_polygons(layer=layer, datatype=datatype, depth=0) if obj is self.top else (
                obj.get_polygons(layer=layer, datatype=datatype))

        def gates(index):
            ref = references[index]
            poly = polygons(ref, "poly")
            if tech.fin_pitch:
                poly = gdstk.boolean(poly, polygons(ref, "gcut"), "not", precision=1)
            return gdstk.boolean(polygons(ref, "diff"), poly, "and", precision=1)

        records = []
        for pair in self.groups[group]["axes"]:
            axis = pair["axis_nm"]
            names = [pair["left"], pair["right"]]
            (a, left), (b, right) = (refs[n] for n in names)
            # Measure the surrounding channel, including unrelated routing, in a
            # symmetric x window. Report differences on just the left half.
            span = max(axis-left[0], right[2]-axis)
            low = min(0, left[1], right[1])
            high = max(self.route["height_nm"], left[3], right[3])
            box = gdstk.rectangle((axis-span, low), (axis, high))
            xor = {}
            for layer in ("met2", "via2", "met3"):
                masks = polygons(self.top, layer)
                reflected = [p.copy().mirror((axis, 0), (axis, 1)) for p in masks]
                west = gdstk.boolean(masks, box, "and", precision=1)
                east = gdstk.boolean(reflected, box, "and", precision=1)
                diff = gdstk.boolean(west, east, "xor", precision=1)
                xor[layer] = round(sum(p.area() for p in diff))
            data = dict(pair, stage="gds_readback", channel_xor_nm2=xor,
                        window_nm=[axis-span, low, axis+span, high])
            if pair["role"] != "passive":
                boxes = sorted(_bounds(g.bounding_box()) for g in gates(a) + gates(b))
                count = len(boxes) // 2
                if not count or len(boxes) != 2*count:
                    raise ValueError("incomplete pair gate geometry")
                # Both references of a centroid pair contain both devices. The
                # recipe gives strip ownership, the masks give all gate centers.
                order = [0]*count + [1]*count
                if pair.get("pattern") == "ABBA":
                    order = [0]*(count//2) + [1]*count + [0]*(count//2)
                elif pair.get("pattern") == "ABBA/BAAB":
                    boxes.sort(key=lambda b: (b[1], b[0]))
                    order = [0, 1, 1, 0, 1, 0, 0, 1]
                    if references[a].x_reflection:
                        order.reverse()
                centers = {n: [] for n in names}
                for k, (x, y, u, v) in zip(order, boxes, strict=True):
                    centers[names[k]].append([(x+u)/2, (y+v)/2])
                data.update(gate_binding="placement", gate_centers_nm=centers,
                            centroids_nm={n: [sum(t)/count for t in zip(*pts)] for n, pts in centers.items()})
            records.append(data)
        self._pairs[group] = records
        return records

    def render(self, box, layers, width, *, channel_only=False):
        view = masks.render(self.frame.gds, self.frame.tech, candidate=self.frame.candidate,
                            viewport_nm=box, layers=layers, width_px=width, channel_only=channel_only)
        if view.metadata["gds_sha256"] != self.sha:
            raise ValueError("GDS changed during inspection")
        return view

    def describe(self, key, index):
        if index is None:
            return dict(net=self.nets[key])
        ref = self.refs[index]
        return dict(member=ref["member"], group=ref["group"])

    def net(self, name):
        trunks = self.route["trunks_nm"]
        if not isinstance(name, str) or name not in trunks:
            raise ValueError("unknown routed net")
        left, right, y, width = trunks[name]
        detail = self.route.get("detail", {}).get(name)
        if detail:
            return dict(name=name, stage="routing", original_trunk_nm=trunks[name],
                        port_nm=self.route["ports_nm"].get(name), wire_nm=detail["length_nm"],
                        via_count=len(detail["cuts_nm"]), **detail)
        risers, neighbors = [], []
        for side, x, py, via in self.route["pins_nm"][name]:
            landing = self.route["height_nm"] - py if side else py
            risers.append(dict(x_nm=x, landing_y_nm=landing, via_y_nm=[y, landing] if via else [y]))
        for neighbor, (a, b, cy, w) in trunks.items():
            overlap = min(b, right) - max(a, left)
            if neighbor != name and overlap > 0 and neighbor not in self.route.get("detail", {}):
                neighbors.append(dict(net=neighbor, overlap_nm=overlap,
                                      gap_nm=abs(cy-y) - (w + width) // 2))
        return dict(name=name, stage="routing", trunk_nm=trunks[name], span_nm=right-left,
                    port_nm=self.route["ports_nm"].get(name), risers=risers,
                    wire_nm=right-left+sum(abs(y-r["landing_y_nm"]) for r in risers),
                    via_count=sum(len(r["via_y_nm"]) for r in risers),
                    parallel=sorted(neighbors, key=lambda n: (n["gap_nm"], n["net"])))

    def probe(self, hits, point):
        """Query the verified LVS database on masks actually hit, when available."""
        path = self.frame.gds.with_name("lvs.lvsdb")
        if not self.frame.geometry.get("lvs", {}).get("clean") or not path.is_file() or not hits:
            return None
        try:
            import klayout.db as db
        except ImportError:
            return None
        lvs = db.LayoutVsSchematic()
        lvs.read(str(path))
        layout = lvs.internal_layout()
        if layout.dbu != .001 or lvs.internal_top_cell().name != self.frame.plan["inputs"]["topology"].upper():
            raise ValueError("LVS database does not match GDS")
        for hit in hits:
            if not hit["layer"].startswith(("met", "via")) or hit["layer"].endswith("res"):
                continue
            index = layout.find_layer(*self.frame.tech.layers[hit["layer"]])
            if index is None:
                continue
            net = lvs.probe_net(lvs.layer_by_index(index), db.DPoint(point[0] / 1000, point[1] / 1000))
            if net is not None:
                hit["extracted_net"] = net.expanded_name()
        return sha256(path.read_bytes()).hexdigest()


def _annotate(scene, view, kind, net, group, marker):
    """Add non-mask overlays in GDS coordinates. Keep the original camera."""
    meta = dict(view.metadata, kind=kind, net=net, group=group, marker_nm=marker)
    box = meta["viewport_nm"]
    step = meta["pixel_to_nm"][0][0]
    lines = ['<g clip-path="url(#window)" transform="scale(1 -1)" fill="none">']

    def rect(bounds, style):
        a, b, c, d = bounds
        lines.append(f'<rect x="{a}" y="{b}" width="{max(step,c-a)}" height="{max(step,d-b)}" {style}/>')

    def label(x, y, text, color="#182e47"):
        lines.append(f'<text transform="scale(1 -1)" x="{x}" y="{-y}" fill="{color}" '
                     f'font-family="sans-serif" font-size="{12*step}" stroke="#f4f8fc" '
                     f'stroke-width="{3*step}" paint-order="stroke">{escape(text)}</text>')

    if net is not None:
        for shapes in view._masks.values():
            for key, _, _, polygon in shapes:
                if scene.nets.get(key) == net:
                    rect(_bounds(polygon.bounding_box()), f'stroke="#d90d68" stroke-width="{step*2}"')
    if kind == "overview" or group is not None:
        for g in scene.groups.values():
            if group is not None and g["id"] != group or _distance(box, g["bounds_nm"]):
                continue
            a, b, c, d = g["bounds_nm"]
            rect(g["bounds_nm"], f'stroke="#365471" stroke-width="{step}" fill="#b8cadd" fill-opacity=".2"')
            for p in g["axes"]:
                x = p["axis_nm"]
                lines.append(f'<path d="M{x} {b}V{d}" stroke="#b20c51" stroke-width="{1.5*step}" '
                             f'stroke-dasharray="{4*step} {3*step}"/>')
            if c-a > 48*step and d-b > 20*step:
                label(a+step*4, d-step*15, " ".join(g["members"])[:int((c-a)/(8*step))-1])
        for name, (x, y) in scene.route["ports_nm"].items():
            if not box[0] <= x <= box[2] or not box[1] <= y <= box[3]:
                continue
            lines.append(f'<circle cx="{x}" cy="{y}" r="{step*3}" fill="#1c2334"/>')
            if name == net or (len(scene.route["ports_nm"]) < 20 and scene.frame.tech.trunk > 6*step):
                x += step*4 if x < (box[0]+box[2])/2 else -step*(8*len(name)+5)
                label(x, y - 4*step, name)
    if group is not None and {"diff", "poly"} <= view._masks.keys():
        for pair in scene.pair_measurements(group):
            if pair.get("pattern") != "ABBA":
                continue
            colors = {pair["left"]: "#1257c5", pair["right"]: "#b70b56"}
            meta.setdefault("gate_colors", {}).update(colors)
            for name, centers in pair["gate_centers_nm"].items():
                for x, y in centers:
                    lines.append(f'<circle cx="{x}" cy="{y}" r="{4*step}" fill="{colors[name]}" '
                                 f'stroke="white" stroke-width="{step}"/>')
    if marker is not None:
        # This is proximity to a marker box, not a DRC spacing measurement.
        radius = scene.frame.tech.slot
        meta["marker_scale_nm"] = radius
        for shapes in view._masks.values():
            for _, _, _, polygon in shapes:
                bounds = _bounds(polygon.bounding_box())
                distance = _distance(marker, bounds)
                if distance < radius:
                    intensity = (1-distance/radius)*.32
                    rect(bounds, f'fill="#ff7420" fill-opacity="{intensity:.3f}"')
        rect(marker, f'stroke="#e10a43" stroke-width="{step*3}" fill="#e10a43" fill-opacity=".14"')
    lines.append("</g>")
    return _attachment(meta, view.svg.replace("</svg>", "".join(lines) + "</svg>"))


def _query(scene, view, point):
    hits = view.at_nm(*point)
    for hit in hits:
        hit.update(scene.describe(hit["id"], hit["instance_index"]))
    digest = scene.probe(hits, point)
    return dict(point_nm=list(point), hits=hits, lvs_sha256=digest)


def _select(scene, view, region):
    window = gdstk.rectangle(region[:2], region[2:])
    hits = []
    for layer, shapes in view._masks.items():
        for key, cell, index, poly in shapes:
            if gdstk.boolean(poly, window, "and", precision=1e-6):
                hits.append(dict(id=key, layer=layer, cell=cell, instance_index=index,
                                 bounds_nm=_bounds(poly.bounding_box()), **scene.describe(key, index)))
    return dict(region_nm=region, hits=hits)


def _camera(scene, point, viewport, marker, net, group):
    if viewport is not None:
        return viewport
    padding = 2 * scene.frame.tech.slot
    if marker is not None:
        return _pad(marker, padding)
    if point is not None:
        return _pad([*point, *point], padding)
    if group is not None:
        return _pad(scene.groups[group]["bounds_nm"], padding)
    if net:
        if "paths_nm" in net:
            points = [p for _, path in net["paths_nm"] for p in path] + net["cuts_nm"]
            xs, ys = zip(*points)
            return _pad([min(xs), min(ys), max(xs), max(ys)], padding)
        left, right, y, _ = net["trunk_nm"]
        ys = [y] + [r["landing_y_nm"] for r in net["risers"]]
        return _pad([left, min(ys), right, max(ys)], padding)
    return scene.bounds


def inspect(frame, *, point_nm=None, viewport_nm=None, layers=None, views=None, width_px=900,
            net=None, group=None, pixel=None, stored=None, marker_nm=None, connectivity=False):
    """Return inline media, routed measurements and all exact point hits.

    A pixel is interpreted only through an attachment saved by the worker.
    Readback from a large array overview resolves device shapes in a local tile.
    """
    scene = Scene(frame)
    if type(width_px) is not int or not 1 <= width_px <= 4096:
        raise ValueError("expected pixel width from 1 to 4096")
    if (pixel is None) != (stored is None):
        raise ValueError("pixel selection requires a stored view")
    region = None
    if pixel is not None:
        region_selection = isinstance(pixel, (list, tuple)) and len(pixel) == 4
        _coordinates(pixel, 4 if region_selection else 2, pixels=True)
        if (not isinstance(stored, dict) or stored.get("kind") not in ("overview", "crop", "marker")
                or stored.get("gds_sha256") != scene.sha or stored.get("candidate") != frame.candidate):
            raise ValueError("stale or non-selectable view")
        if any(v is not None for v in (point_nm, viewport_nm, layers, marker_nm, group, net)):
            raise ValueError("pixel selections use the stored camera and layers")
        layers, width_px, viewport_nm = stored["layers"], stored["width_px"], stored["viewport_nm"]
        large = stored.get("scope") == "top_cell_polygons"
        view = scene.render(viewport_nm, layers, width_px, channel_only=large)
        original = _annotate(scene, view, stored["kind"], stored["net"], stored["group"], stored["marker_nm"])
        if any(stored.get(k) != v for k, v in original.items() if k != "data"):
            raise ValueError("stale view metadata")
        if region_selection:
            a, d = view.pixel_to_nm(*pixel[:2])
            c, b = view.pixel_to_nm(*pixel[2:])
            view.at_nm(a, d)
            view.at_nm(c, b)
            if a >= c or b >= d:
                raise ValueError("empty or reversed pixel selection")
            region = [a, b, c, d]
            viewport_nm = [floor(a), floor(b), ceil(c), ceil(d)]
            if large and sum(_distance(region, r["bounds_nm"]) == 0 for r in scene.refs) > 100:
                raise ValueError("zoom in before selecting more than 100 array references")
        else:
            point_nm = view.pixel_to_nm(*pixel)
            view.at_nm(*point_nm)
        if large and not region_selection:
            center = [round(v) for v in point_nm]
            viewport_nm = _pad([*center, *center], frame.tech.slot)
    elif point_nm is not None:
        _coordinates(point_nm, 2)
    if marker_nm is not None:
        _coordinates(marker_nm, 4)
        if marker_nm[0] > marker_nm[2] or marker_nm[1] > marker_nm[3]:
            raise ValueError("reversed marker bounds")
    if group is not None and (not isinstance(group, str) or group not in scene.groups):
        raise ValueError("unknown group")
    summary = scene.net(net) if net is not None else None
    box = _camera(scene, point_nm, viewport_nm, marker_nm, summary, group)
    if views is None:
        views = ["marker" if marker_nm is not None else "overview" if box == scene.bounds else "crop"]
    kinds = ("overview", "crop", "marker", "section_x", "section_y", "stack_3d")
    if not isinstance(views, list) or any(k not in kinds for k in views) or len(set(views)) != len(views):
        raise ValueError(f"expected distinct views from {kinds}")
    if "marker" in views and marker_nm is None:
        raise ValueError("marker view requires marker_nm")
    if any(k in views for k in ("section_x", "section_y")) and point_nm is None:
        raise ValueError("sections require a point")
    if layers is None and any(k in views for k in kinds[3:]):
        layers = ["met2", "via2", "met3"]
    _validate_camera(box, width_px, frame.tech, layers)
    visible = [g for g in scene.groups.values() if group is None or g["id"] == group]
    result = dict(attachments=[], hits=[], groups=visible, interface=interface.measure(scene))
    if type(connectivity) is not bool:
        raise ValueError("expected a boolean connectivity selection")
    if connectivity:
        result["connectivity"] = wiring.trace(scene.top, frame.tech, scene.route)
    if group is not None:
        result["pairs"] = scene.pair_measurements(group)
    if summary is not None:
        result["net"] = summary
    if not views and point_nm is None and marker_nm is None and region is None:
        return result
    view = scene.render(box, layers, width_px, channel_only=scene.large and views == ["overview"]
                        and point_nm is None and marker_nm is None and region is None)
    if point_nm is not None:
        result.update(_query(scene, view, point_nm))
    if region is not None:
        result.update(_select(scene, view, region))
    if marker_nm is not None:
        neighbors = []
        for layer, shapes in view._masks.items():
            for key, _, index, poly in shapes:
                bounds = _bounds(poly.bounding_box())
                neighbors.append(dict(id=key, layer=layer, bounds_nm=bounds, **scene.describe(key, index),
                                      bbox_gap_nm=_distance(marker_nm, bounds)))
        result["nearby"] = sorted(neighbors, key=lambda n: (n["bbox_gap_nm"], n["id"]))[:16]
    for kind in views:
        if kind in kinds[:3]:
            item = _annotate(scene, view, kind, net, group, marker_nm)
        else:
            item = _project(scene, view, kind, point_nm)
        result["attachments"].append(item)
    return result


_STACK = ("dnwell", "pwell", "lvpwell", "nwell", "nplus", "pplus", "fin", "tap", "diff", "poly",
          "gcut", "sdt", "lig", "lisd", "contact", "met1", "via1", "met2", "via2", "met3", "via3",
          "met4", "mimtop", "via4", "met5")


def _segments(polygon, axis, at, low, high):
    """Intersect the polygon with a closed line, including coincident edges."""
    pts = polygon.points
    cuts = {low, high}
    for p, q in zip(pts, [*pts[1:], pts[0]]):
        a, b = p[axis], q[axis]
        if min(a, b) <= at <= max(a, b):
            u, v = p[1-axis], q[1-axis]
            values = (u, v) if a == b else (u + (v-u) * (at-a) / (b-a),)
            cuts.update(float(t) for t in values if low < t < high)
    ordered = sorted(cuts)
    for a, b in zip(ordered, ordered[1:]):
        mid = (a + b) / 2
        if polygon.contain((at, mid) if axis == 0 else (mid, at)):
            yield [a, b]


def _project(scene, view, kind, point):
    meta = view.metadata
    info = {k: meta[k] for k in ("candidate", "pdk", "top", "gds_sha256", "stage", "legend", "viewport_nm")}
    order = [k for k in _STACK if k in info["legend"]]
    if len(order) != len(info["legend"]):
        raise ValueError("choose physical mask layers for projection")
    width = max(360, meta["width_px"])
    box = info["viewport_nm"]
    left, bottom, right, top = box
    stack = kind == "stack_3d"
    axis = 0 if kind == "section_x" else 1
    lo, hi = box[1-axis], box[3-axis]
    margin = 100
    usable = width - margin - 24
    x_step = usable / (hi-lo)
    scale = min(usable / (right-left + .48*(top-bottom)), 240 / (.32*(top-bottom)))
    rise = scale * .32 * (top-bottom) if stack else 0
    gap = round(rise + 52) if stack else 62
    height = gap * len(order) + 104
    objects, lines = [], []
    if stack:
        title = "Exploded mask stack"
        camera = dict(projection="parallel", basis_xy=[[1, .48], [0, -.32]], px_per_nm=scale)
    else:
        title = f'Cross section at {"xy"[axis]} = {point[axis]} nm'
        camera = dict(fixed_axis="xy"[axis], at_nm=point[axis], horizontal_axis="yx"[axis],
                      span_nm=[lo, hi], px_per_nm=x_step)
    lines.append(f'<text x="16" y="24" font-size="16" font-weight="bold">{title}</text>')
    lines.append('<text x="16" y="45">Vertical spacing is schematic</text>')
    window = gdstk.rectangle(box[:2], box[2:])

    for i, layer in enumerate(order):
        y = height - 56 - i*gap
        color = meta["legend"][layer]["color"]
        lines.append(f'<text x="16" y="{y+5}" font-weight="bold">{layer}</text>')

        def project(points):
            return " ".join(f"{margin+scale*(a-left+.48*(b-bottom)):.3f},{y-scale*.32*(b-bottom):.3f}"
                            for a, b in points)

        if stack:
            lines.append(f'<polygon points="{project(window.points)}" fill="#dce5ed" stroke="#bccdda"/>')
        else:
            lines.append(f'<path d="M{margin} {y}h{usable}" stroke="#c4d3e0"/>')
        labels = []
        for key, _, index, poly in view._masks[layer]:
            obj = dict(id=key, layer=layer, **scene.describe(key, index))
            style = f'data-shape="{key}" fill="{color}" stroke="#223650" stroke-width=".8"'
            if stack:
                clipped = gdstk.boolean(poly, window, "and", precision=1)
                if not clipped:
                    continue
                for shape in clipped:
                    lines.append(f'<polygon points="{project(shape.points)}" {style}/>')
            else:
                intervals = list(_segments(poly, axis, point[axis], lo, hi))
                if not intervals:
                    continue
                obj["intervals_nm"] = intervals
                for a, b in intervals:
                    x = margin + (a-lo)*x_step
                    lines.append(f'<rect x="{x}" y="{y-15}" width="{(b-a)*x_step}" height="30" {style}/>')
                    if "net" in obj and (b-a)*x_step > 8*len(obj["net"]):
                        labels.append(f'<text x="{x+4}" y="{y+4}" fill="#fff" stroke="#203453" '
                                      f'stroke-width="3" paint-order="stroke">{escape(obj["net"])}</text>')
            objects.append(obj)
            if len(objects) > 4096:
                raise ValueError("zoom in before projecting more than 4096 shapes")
        lines.extend(labels)
    if not stack:
        cursor = margin + x_step * (point[1-axis]-lo)
        lines.extend([f'<path d="M{cursor} 64V{height-32}" stroke="#db1453" stroke-dasharray="4 3"/>',
                      f'<text x="{margin}" y="{height-12}">{lo} nm</text>',
                      f'<text x="{width-24}" y="{height-12}" text-anchor="end">{hi} nm</text>'])
    info.update(kind=kind, layers=order, camera=dict(camera, layer_pitch_px=gap, origin_px=[margin, height-56]),
                objects=objects, width_px=width, height_px=height, units="nm", vertical="schematic")
    return _attachment(info, _svg(width, height, lines))


def _common(frames, viewport_nm, layers, width_px):
    if not frames or type(width_px) is not int or not 1 <= width_px <= 4096:
        raise ValueError("expected candidates and a valid pixel width")
    inputs = [{k: v for k, v in f.plan["inputs"].items() if k not in ("short_wires", "refine_wires")}
              for f in frames]
    if any(data != inputs[0] for data in inputs):
        raise ValueError("cannot align different design inputs")
    scenes = [Scene(f) for f in frames]
    overview = viewport_nm is None and any(s.large for s in scenes)
    box = _union(s.bounds for s in scenes) if viewport_nm is None else viewport_nm
    _validate_camera(box, width_px, scenes[0].frame.tech, layers)
    return [(scene, scene.render(box, layers, width_px, channel_only=overview)) for scene in scenes]


def compare(before, after, *, viewport_nm=None, layers=None, width_px=900):
    """Aligned crops, exact mask changes and reassignments on common channel metal."""
    (a, old), (b, new) = _common([before, after], viewport_nm, layers, width_px)
    kind = "overview" if old.metadata.get("scope") else "crop"
    images = [_annotate(s, v, kind, None, None, None) for s, v in ((a, old), (b, new))]
    box = old.metadata["viewport_nm"]
    window = gdstk.rectangle(box[:2], box[2:])
    changes, bindings = {}, []
    colors = dict(removed="#e5385a", added="#008d78", reassigned="#7a3ed4")
    left, bottom, right, top = box
    lines = ['<g transform="scale(1 -1)">',
             f'<rect x="{left}" y="{bottom}" width="{right-left}" height="{top-bottom}" fill="#f4f8fc"/>']

    def clipped(view, scene, layer):
        grouped = defaultdict(list)
        for key, _, _, poly in view._masks[layer]:
            grouped[scene.nets.get(key)].append(poly)
        return {name: gdstk.boolean(polys, window, "and", precision=1) for name, polys in grouped.items()}

    for layer in old.metadata["layers"]:
        p, q = clipped(old, a, layer), clipped(new, b, layer)
        l1 = [poly for group in p.values() for poly in group]
        l2 = [poly for group in q.values() for poly in group]
        delta = dict(removed=gdstk.boolean(l1, l2, "not", precision=1),
                     added=gdstk.boolean(l2, l1, "not", precision=1), reassigned=[])
        # A geometrically unchanged segment can switch nets even if the riser
        # grew or shrank. Intersect actual masks instead of comparing box IDs.
        for source, polys in p.items():
            if source is None or not polys:
                continue
            still = gdstk.boolean(polys, q.get(source, []), "not", precision=1)
            if not still:
                continue
            for target, others in q.items():
                if target is None or source == target:
                    continue
                common = gdstk.boolean(still, others, "and", precision=1)
                if common:
                    delta["reassigned"].extend(common)
                    bindings.append(dict(layer=layer, before=source, after=target,
                                         bounds_nm=[_bounds(s.bounding_box()) for s in common]))
        changes[layer] = {}
        for change, shapes in delta.items():
            changes[layer][change + "_nm2"] = sum(shape.area() for shape in shapes)
            for shape in shapes:
                points = " ".join(f"{int(x)},{int(y)}" for x, y in shape.points)
                lines.append(f'<polygon data-layer="{layer}" points="{points}" fill="{colors[change]}"/>')
    lines.append("</g>")
    meta = dict(new.metadata, parent=before.candidate, parent_gds_sha256=a.sha, kind="mask_delta",
                changes=colors, channel_bindings=bindings)
    background = new.svg[:new.svg.index('<g transform=')]
    svg = background + "".join(lines) + "</svg>"
    images.append(_attachment(meta, svg))
    plates = [f.plan["placement"]["mim_bottom"] for f in (before, after)]
    changed = {k: [p.get(k) for p in plates] for k in sorted(set().union(*plates)) if plates[0].get(k) != plates[1].get(k)}
    return dict(attachments=images, layer_changes=changes, changed_bindings=dict(channel=bindings, mim_bottom=changed))


def branch(frames, actions, *, viewport_nm=None, layers=None, width_px=900):
    """Fixed-camera SVG animation. Each embedded frame is an independently hashed SVG."""
    if len(frames) != len(actions) or not 2 <= len(frames) <= 64:
        raise ValueError("expected 2 to 64 frames with one action per frame")
    items = _common(frames, viewport_nm, layers, width_px)
    meta = dict(items[0][1].metadata)
    index = []
    lines = []
    height = meta["height_px"] + 56
    for i, ((scene, view), action) in enumerate(zip(items, actions, strict=True)):
        f = scene.frame
        image = _annotate(scene, view, "overview", None, None, None)
        raw = image["data"].encode()
        values = ";".join("1" if j == i else "0" for j in range(len(frames)))
        index.append(dict(frame=i, candidate=f.candidate, action=action, gds_sha256=scene.sha,
                          area_um2=f.geometry["area_um2"], routing_length_nm=scene.route["length_nm"],
                          view_id=image["id"], svg_sha256=sha256(raw).hexdigest()))
        title = f'{i+1}/{len(frames)}   {f.candidate[:12]}    {f.geometry["area_um2"]:g} µm²   {scene.route["length_nm"]} nm'
        lines.extend([f'<g opacity="{int(i == 0)}">',
                      f'<animate attributeName="opacity" values="{values}" calcMode="discrete" '
                      f'dur="{len(frames)}s" repeatCount="indefinite"/>',
                      f'<text x="8" y="20" font-weight="bold">{escape(title)}</text>',
                      f'<text x="8" y="40">{escape(json.dumps(action, sort_keys=True))}</text>',
                      f'<image x="0" y="56" width="{width_px}" height="{meta["height_px"]}" '
                      f'href="data:image/svg+xml;base64,{b64encode(raw).decode()}"/></g>'])
    meta.pop("pixel_to_nm")
    meta.update(kind="branch_video", frames=index, height_px=height, seconds_per_edit=1,
                time_axis="optimization steps", image_offset_px=[0,56])
    return dict(frames=index, attachments=[_attachment(meta, _svg(width_px, height, lines))])


def _trace(directory, probe):
    """Load the exact solver output selected by postlayout.run_corner."""
    import re
    import numpy as np

    report = json.loads((directory / "result.json").read_text())
    run = directory / "refined" if report.get("refined") else directory
    post = run / "post"
    pulse = (post / "pulse.dat").exists()
    path = post / ("pulse.dat" if pulse else "traces.dat")
    commercial = report.get("simulator") in ("hspice", "spectre")
    name = "pulse" if pulse else "functional"
    deck = (post / (name + (".sp" if commercial else ".cir"))).read_text()
    analysis = re.search(r"^\.?tran (.*)$", deck, flags=re.M)
    if not analysis:
        raise ValueError("expected a transient analysis")
    trace_index = directory / "traces.json"
    entry = None
    if trace_index.exists():
        entry, = [r for r in json.loads(trace_index.read_text()) if r["side"] == "post"
                  and Path(r["path"]).name == path.name]
    if commercial:
        # The paired print reader reconstructs power and differential
        # probes before saving the measured columns in traces.dat.
        if not entry or entry["axis"] != "time_s":
            raise ValueError("missing transient trace metadata")
        signals = entry["probes"]
    else:
        signals = ["v(out)"] if pulse else re.findall(r"^let trace\d+ = (.*)$", deck, flags=re.M)
    if not signals:
        raise ValueError("missing transient probes")
    if probe is None:
        probe = "v(out)" if "v(out)" in signals else signals[0]
    if not isinstance(probe, str):
        raise ValueError("expected a probe name")
    probe = probe.lower()
    if probe not in signals and f"v({probe})" in signals:
        probe = f"v({probe})"
    if probe not in signals:
        raise ValueError(f"expected a recorded probe from {signals}")
    col = signals.index(probe) + 1
    table = np.loadtxt(path, ndmin=2)
    if (len(table) < 2 or table.shape[1] != len(signals)+1 or not np.isfinite(table).all()
            or np.any(np.diff(table[:, 0]) <= 0)):
        raise ValueError("invalid transient samples")
    source = dict(candidate=report["gds_sha256"], gds_sha256=report["gds_sha256"],
                  sha256=sha256(path.read_bytes()).hexdigest(), file=str(path.relative_to(directory)),
                  column=col, samples=len(table), sweep=analysis.group(1), axis="time_s", probe=probe)
    if entry:
        if (source["sha256"] != entry["sha256"] or entry["condition_id"] != report["condition_id"]
                or entry["probes"][col - 1] != probe):
            raise ValueError("stale trace metadata")
        source.update(path=entry["path"], max_step_s=entry["max_step_s"],
                      windows={k: v for k, v in entry["windows"].items() if v["column"] == col})
    return report, source, table[:, 0] * 1e9, table[:, col]


def waveform(before_corner_dir, after_corner_dir, *, probe=None, window_ns=None):
    """Interpolate on the union of both nonuniform grids and integrate the signed delta."""
    import numpy as np

    a, p, ta, ya = _trace(Path(before_corner_dir), probe)
    b, q, tb, yb = _trace(Path(after_corner_dir), p["probe"])
    identity = ("pdk", "topology", "corner", "condition_id", "design_id", "temperature_c", "vdd_v",
                "model_revision", "refined", "lumped_nets", "seeded_dc", "simulator", "extractor", "rc_corner")
    if (any(k not in a or k not in b for k in identity[:7]) or any(a.get(k) != b.get(k) for k in identity)
            or p["sweep"] != q["sweep"] or p.get("max_step_s") != q.get("max_step_s")
            or p.get("windows") != q.get("windows")):
        raise ValueError("incomparable conditions or solver settings")
    start, end = float(max(ta[0], tb[0])), float(min(ta[-1], tb[-1]))
    if window_ns is None:
        window_ns = [start, end]
    if (not isinstance(window_ns, (list, tuple)) or len(window_ns) != 2
            or any(type(x) not in (int, float) or not isfinite(x) for x in window_ns)
            or not start <= window_ns[0] < window_ns[1] <= end):
        raise ValueError("expected an increasing window inside both traces")
    low, high = window_ns
    times = np.unique(np.concatenate(([low, high], ta[(ta > low) & (ta < high)], tb[(tb > low) & (tb < high)])))
    old, new = np.interp(times, ta, ya), np.interp(times, tb, yb)
    diff = new-old
    mean = float(np.dot(np.diff(times), (diff[:-1]+diff[1:]) / 2) / (high-low))
    name = p["probe"]
    unit = "V" if name.startswith("v(") and "*" not in name else "A" if name.startswith("i(") else "derived"
    legend = dict(parent="#285fa4", candidate="#ef743b", delta="#008778")
    lines = [f'<text x="18" y="26" font-size="17" font-weight="bold">{escape(a["corner"])}    '
             f'{escape(name)}   ({unit})</text>',
             '<text x="610" y="26" fill="#285fa4">Parent</text><text x="699" y="26" fill="#ef743b">Candidate</text>',
             f'<text x="100" y="382">{low:g} ns</text>',
             f'<text x="870" y="382" text-anchor="end">{high:g} ns</text>',
             f'<text x="100" y="236" fill="#008778">Candidate minus parent   ·   Mean {mean:.8g} {unit}</text>']
    ranges = []
    for top, bottom, curves in ((46, 204, dict(parent=old, candidate=new)), (252, 358, dict(delta=diff))):
        minimum = float(min(values.min() for values in curves.values()))
        maximum = float(max(values.max() for values in curves.values()))
        if minimum == maximum:
            pad = max(1e-12, abs(minimum) * .001)
            minimum -= pad
            maximum += pad
        ranges.append([minimum, maximum])
        for y, v in [(top, maximum), (bottom, minimum)]:
            lines.extend([f'<path d="M100 {y}h770" stroke="#c3d3e1"/>',
                          f'<text x="94" y="{y+4}" text-anchor="end">{v:.6g}</text>'])
        for label, values in curves.items():
            # Keep both extrema in each bucket for long traces. Measurements
            # above always use every raw sample and interpolated endpoint.
            keep = {0, len(times)-1}
            for indices in np.array_split(np.arange(len(times)), min(770, len(times))):
                keep.update((indices[values[indices].argmin()], indices[values[indices].argmax()]))
            pts = " ".join(f"{100+770*(times[i]-low)/(high-low):.3f},"
                           f"{bottom-(bottom-top)*(values[i]-minimum)/(maximum-minimum):.3f}" for i in sorted(keep))
            lines.append(f'<polyline points="{pts}" fill="none" stroke="{legend[label]}" stroke-width="1.8"/>')
    info = dict(kind="waveform_delta", stage="simulation", legend=legend, layers=[], corner=a["corner"],
                condition_id=a["condition_id"], candidate=q["candidate"], parent=p["candidate"], traces=[p, q],
                units=unit, probe=name, window_ns=list(window_ns), mean_delta=mean, ranges=ranges,
                width_px=900, height_px=400, axis="time_ns")
    return dict(attachments=[_attachment(info, _svg(900, 400, lines))], mean_delta=mean,
                probe=name, window_ns=list(window_ns), units=unit)
