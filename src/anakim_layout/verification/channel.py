"""Read back local channel replacements independently of the path finder."""

from collections import defaultdict

import gdstk


def _contains(box, x, y, dx, dy):
    return box[0] <= x-dx and box[1] <= y-dy and box[2] >= x+dx and box[3] >= y+dy


def _gap(a, b):
    return max(a[0]-b[2], b[0]-a[2], a[1]-b[3], b[1]-a[3])


def check(path, tech, selected):
    """Check actual cuts, endpoint coverage, spacing and keepouts before DRC and LVS."""
    ch, options = selected.channel, selected.route_options
    top, = gdstk.read_gds(path, unit=1e-9).top_level()
    x0, y0 = map(round, top.bounding_box()[0])
    markers = defaultdict(list)
    for obstacle in options.get("keepouts", []):
        a, b, c, d = obstacle["rect_nm"]
        markers[obstacle["layer"]].append((a+x0, b+y0, c+x0, d+y0))
    masks = defaultdict(list)
    own = defaultdict(list)
    expected = ((n, layer, box) for n in ch.trunks for layer, box in ch.rectangles(n, tech))
    for polygon, (net, layer, expected_box) in zip(top.polygons, expected, strict=True):
        box = tuple(round(z) for point in polygon.bounding_box() for z in point)
        a, b, c, d = box
        if (box != tuple(expected_box) or (polygon.layer, polygon.datatype) != tech.layers[layer]
                or any(z % tech.grid for z in box) or abs((c-a)*(d-b)-polygon.area()) > .01):
            raise ValueError(f"incorrect local mask on {layer} for {net}")
        if any(_gap(box, keepout) < 0 for keepout in markers[layer]):
            raise ValueError(f"local keepout hit on {layer} for {net}")
        masks[layer].append((net, box))
        own[net, layer].append(box)
    for net, point in options.get("ports_nm", {}).items():
        if tuple(ch.labels[net]) != (x0+point[0], y0+point[1]):
            raise ValueError(f"incorrect local port {net}")
    size, gap = tech.cut["via2"]
    clearances = dict(met2=tech.space, met3=min(tech.space, tech.pitch-tech.riser), via2=gap)
    for net in ch.detail:
        for layer, clearance in clearances.items():
            for box in own[net, layer]:
                for other, neighbor in masks[layer]:
                    if (other != net or layer == "via2" and box is not neighbor) and _gap(box, neighbor) < clearance:
                        raise ValueError(f"local {layer} clearance between {net} and {other}")
        device_cuts = set()
        m2, m3 = own[net, "met2"], own[net, "met3"]
        for upper, x, py, via in ch.pins[net]:
            y = ch.height-py if upper else py
            if not any(_contains(b, x, y, tech.riser//2, tech.riser_end) for b in m3):
                raise ValueError(f"missing device lead for {net}")
            if via:
                device_cuts.add((x, y))
        if net in ch.labels and not any(_contains(b, *ch.labels[net], tech.riser_end, ch.trunks[net][3]//2)
                                        for b in m2):
            raise ValueError(f"missing exit for {net}")
        for a, b, c, d in own[net, "via2"]:
            x, y = (a+c)//2, (b+d)//2
            if c-a != size or d-b != size or not any(_contains(r, x, y, tech.riser//2, tech.riser_end) for r in m3):
                raise ValueError(f"invalid M3 via landing for {net}")
            if (x, y) in device_cuts:
                device_cuts.remove((x, y))  # Lower metal belongs to the device cell.
            elif not any(_contains(r, x, y, tech.riser_end, tech.trunk//2) for r in m2):
                raise ValueError(f"invalid M2 via landing for {net}")
        if device_cuts:
            raise ValueError(f"missing device cut for {net}")
