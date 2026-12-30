"""Repair selected channel nets without moving the placed rows or other tracks."""

from collections import defaultdict
from dataclasses import replace
from itertools import pairwise

from . import maze
from .routing import segment

LAYERS = ("met2", "via2", "met3")
MAX_NETS = 16
MAX_PINS = 128


def overlap(a, b):
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def expand(box, dx, dy):
    a, b, c, d = box
    return a-dx, b-dy, c+dx, d+dy


def outline(selected, tech):
    """Include device overhang and channel metal, including single-row layouts."""
    boxes = []
    channel = selected.channel
    for upper, row in enumerate(selected.rows):
        mates = {p.right for p, _ in row.pairs}
        for name, cell, x, y in row.cells:
            a, b, c, d = cell.bounds()
            if name in mates:
                a, c = cell.slots*tech.slot-c, cell.slots*tech.slot-a
            if upper:
                y, b, d = channel.height-y, -d, -b
            boxes.append((x+a, y+b, x+c, y+d))
    boxes.extend(box for n in channel.trunks for _, box in channel.rectangles(n, tech))
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def stage_area(network, selected, stage, tech):
    """Only private nets with every terminal in this slice may change."""
    from .plans import array_stages
    stages, _, owners = array_stages(network)
    if not selected.array or stage not in stages:
        raise ValueError("unknown array stage")
    members, outside, inside, spans = set(), set(network.ports), set(), []
    for d in network.mos + network.passives:
        nets = (d.d, d.g, d.s, d.b) if hasattr(d, "g") else (d.a, d.b)
        if owners[d.name] == stage:
            members.add(d.name)
            inside.update(nets)
        else:
            outside.update(nets)
    for row in selected.rows:
        for name, cell, x, _ in row.cells:
            if name in members:
                spans.append((x, x + cell.slots*tech.slot))
    bounds = min(a for a, _ in spans), 0, max(b for _, b in spans), selected.channel.height
    return members, inside - outside, inside & outside, bounds


def _absolute(options, channel, tech, bounds):
    if not isinstance(options, dict) or options.keys() - {"ports_nm", "keepouts", "stage", "supply_vias"}:
        raise ValueError("invalid local routing options")
    x0, y0, _, _ = bounds

    def position(values, size):
        if (not isinstance(values, list) or len(values) != size
                or any(type(v) is not int or v % tech.grid or not 0 <= v < 2**32 for v in values)):
            raise ValueError("invalid local routing coordinates")
        return tuple(v + (x0 if i % 2 == 0 else y0) for i, v in enumerate(values))

    blocked, ports = defaultdict(list), {}
    obstacles = options.get("keepouts", [])
    if not isinstance(obstacles, list) or len(obstacles) > 128:
        raise ValueError("expected at most 128 local keepouts")
    for item in obstacles:
        if not isinstance(item, dict) or item.keys() != {"layer", "rect_nm"} or item["layer"] not in LAYERS:
            raise ValueError("invalid local keepout")
        box = position(item["rect_nm"], 4)
        if box[0] >= box[2] or box[1] >= box[3]:
            raise ValueError("empty local keepout")
        blocked[item["layer"]].append(box)
    coordinates = options.get("ports_nm", {})
    if not isinstance(coordinates, dict):
        raise ValueError("expected fixed port coordinates by name")
    for net, point in coordinates.items():
        x, y = position(point, 2)
        if net not in channel.labels or x != channel.labels[net][0]:
            raise ValueError(f"fixed port {net} outside original exit column")
        if (x, y) != channel.labels[net]:
            half = channel.trunks[net][3]//2
            if not half <= y <= channel.height-half:
                raise ValueError(f"fixed port {net} outside the channel")
            ports[net] = (x, y)
    return blocked, ports


def _original(channel, tech, net):
    left, right, y, _ = channel.trunks[net]
    paths = [["met2", [(left+tech.riser_end, y), (right-tech.riser_end, y)]]]
    cuts = []
    length = right-left
    for top, x, py, via in channel.pins[net]:
        landing = channel.height-py if top else py
        paths.append(["met3", [(x, landing), (x, y)]])
        cuts.append((x, y))
        if via:
            cuts.append((x, landing))
        length += abs(y-landing)
    return dict(paths_nm=paths, cuts_nm=cuts, length_nm=length, methods=[])


def _spacing(tech, layer):
    if layer == "via2":
        return tech.cut["via2"][1]
    return tech.space if layer == "met2" else min(tech.space, tech.pitch-tech.riser)


def _obstacles(tech, channel, net, blocked, pending):
    result = {layer: list(blocked[layer]) for layer in LAYERS}
    for other in channel.trunks:
        if other == net:
            continue
        for layer, box in channel.rectangles(other, tech):
            space = _spacing(tech, layer)
            if other in pending and layer != "via2":
                # Reserve the two endpoints while the rest of this wire is up for repair.
                a, b, c, d = box
                if layer == "met2":
                    boxes = [(a, b, a+2*tech.riser_end, d), (c-2*tech.riser_end, b, c, d)]
                else:
                    boxes = [(a, b, c, b+2*tech.riser_end), (a, d-2*tech.riser_end, c, d)]
            else:
                boxes = [box]
            result[layer].extend(expand(r, space, space) for r in boxes)
    return result


def _path(tech, layer, width, start, end, bounds, obstacles, methods):
    """Reserve the original lead inside a device row. Bends stay in the open channel."""
    straight = start[1] == end[1] if layer == "met2" else start[0] == end[0]
    if straight:
        metal = segment(tech, layer, width, start, end)
        if not any(overlap(metal, r) for r in obstacles):
            return [start, end]
    if layer == "met2" and width > 2*tech.riser_end:
        raise ValueError("cannot narrow a wide trunk at a bend")
    _, _, dx, dy = segment(tech, layer, width, (0, 0), (0, 0))
    region = expand(bounds, -dx, -dy)
    a, b = start, end
    if layer == "met3":
        def clamp(p):
            return p[0], max(region[1], min(p[1], region[3]))
        a, b = clamp(start), clamp(end)
        for p, q in ((start, a), (end, b)):
            if any(overlap(segment(tech, layer, width, p, q), r) for r in obstacles):
                raise ValueError("blocked device lead")
    path, method = maze.find(a, b, region, [expand(r, dx, dy) for r in obstacles], tech.pitch)
    methods.append(method)
    return maze.simplify([start, *path, end])


def _reroute(tech, channel, net, boxes, bounds, port):
    data = _original(channel, tech, net)
    (layer, (start, end)), *risers = data["paths_nm"]
    left, right, y, width = channel.trunks[net]
    stops = {start, end}
    if port:
        original = channel.labels[net]
        if original not in stops:
            raise ValueError("port is not a channel endpoint")
        stops.remove(original)
        stops.add(port)
    methods = data["methods"]
    cuts, paths = [], []
    size, space = tech.cut["via2"]
    half = size//2
    reserved = set(data["cuts_nm"])
    for (_, (landing, trunk)), pin in zip(risers, channel.pins[net], strict=True):
        # Only the trunk end of a riser can change columns. Retain each device cut.
        failure = None
        reserved.discard(trunk)
        for offset in (0, 1, -1, 2, -2, 3, -3, 4, -4):
            if offset and not bounds[1]+tech.riser_end <= y <= bounds[3]-tech.riser_end:
                continue
            x = trunk[0] + offset*tech.pitch
            site = (x, y)
            box = expand((x, y, x, y), half, half)
            if (x-tech.riser_end < left or x+tech.riser_end > right
                    or any(overlap(box, r) for r in boxes["via2"])
                    or any(abs(x-u) < size+space and abs(y-v) < size+space for u, v in reserved)):
                continue
            try:
                path = _path(tech, "met3", width, landing, site, bounds, boxes["met3"], methods)
            except ValueError as exc:
                failure = exc
                continue
            paths.append(["met3", path])
            cuts.append(site)
            reserved.add(site)
            stops.add(site)
            if pin[-1]:
                cuts.append(landing)
            break
        else:
            raise ValueError(f"no reachable via at {trunk}: {failure or 'blocked cut'}")
    stops = sorted(stops)
    trunk_path = [stops[0]]
    for a, b in pairwise(stops):
        trunk_path.extend(_path(tech, layer, width, a, b, bounds, boxes[layer], methods)[1:])
    paths.insert(0, [layer, maze.simplify(trunk_path) if len(stops) > 1 else stops*2])
    length = 2*tech.riser_end + sum(maze.distance(a, b) for _, path in paths for a, b in pairwise(path))
    return dict(paths_nm=paths, cuts_nm=cuts, methods=methods, length_nm=length)


def _reinforce(tech, channel, net, boxes, bounds):
    """Add one cut beside each feasible in-channel supply transition."""
    data = _original(channel, tech, net)
    left, right, y, width = channel.trunks[net]
    end, radius = tech.riser_end, tech.riser//2
    size, space = tech.cut["via2"]
    step = size+space
    pads = []
    for _, (_, (x, _)) in data["paths_nm"][1:]:
        for cx in (x+step, x-step):
            pad = (min(x, cx)-radius, y-end, max(x, cx)+radius, y+end)
            cut = expand((cx, y, cx, y), size//2, size//2)
            if (cx-end < left or cx+end > right or width < tech.trunk
                    or pad[0] < bounds[0] or pad[2] > bounds[2] or y-end < 0 or y+end > bounds[3]
                    or any(overlap(pad, b) for b in boxes["met3"])
                    or any(overlap(cut, b) for b in boxes["via2"])
                    or any(abs(cx-a) < step and abs(y-b) < step for a, b in data["cuts_nm"])):
                continue
            pads.append(pad)
            data["cuts_nm"].append((cx, y))
            break
    if pads:
        data.update(pads_nm=pads, methods=["supply_vias"])
        return data


def repair(network, tech, selected, options):
    """Recreate the same local repair from the straight channel and user constraints."""
    base = selected.channel
    outline_nm = outline(selected, tech)
    blocked, ports = _absolute(options, base, tech, outline_nm)
    bounds = outline_nm[0], 0, outline_nm[2], base.height
    targets = set(ports)
    for net in base.trunks:
        if any(overlap(box, r) for layer, box in base.rectangles(net, tech) for r in blocked[layer]):
            targets.add(net)
    supply = options.get("supply_vias", False)
    if type(supply) is not bool or "supply_vias" in options and not supply:
        raise ValueError("invalid supply via option")
    if supply:
        if targets or selected.array:
            raise ValueError("evaluate redundant vias separately from local repairs")
        targets = {"VDD", "VSS"} & base.trunks.keys()
    if selected.array or "stage" in options:
        _, private, _, bounds = stage_area(network, selected, options.get("stage"), tech)
        if not targets <= private:
            raise ValueError(f"routing outside stage: {sorted(targets-private)}")
    if not targets or len(targets) > MAX_NETS or sum(len(base.pins[n]) for n in targets) > MAX_PINS:
        raise ValueError("local routing requires 1 to 16 affected nets and at most 128 pins")
    order = sorted(targets)
    tried = set()
    while tuple(order) not in tried and len(tried) < 3:
        tried.add(tuple(order))
        channel = replace(base, detail={})
        for i, net in enumerate(order):
            boxes = _obstacles(tech, channel, net, blocked, [] if supply else order[i+1:])
            try:
                if supply:
                    data = _reinforce(tech, channel, net, boxes, bounds)
                    if not data:
                        continue
                else:
                    data = _reroute(tech, channel, net, boxes, bounds, ports.get(net))
                channel.detail[net] = data
                channel.length += data["length_nm"] - _original(base, tech, net)["length_nm"]
                if any(overlap(box, b) for layer, box in channel.rectangles(net, tech) for b in blocked[layer]):
                    raise ValueError("blocked landing or fixed lead")
            except ValueError as exc:
                failure = f"{net}: {exc}"
                order = [net, *order[:i], *order[i+1:]]
                break
        else:
            if not channel.detail:
                raise ValueError("no legal redundant supply cut")
            return replace(channel, labels={**base.labels, **ports})
    raise ValueError(f"local route failed for {failure}")
