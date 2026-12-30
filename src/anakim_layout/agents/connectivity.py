"""Trace top-cell channel metal independently of labels and planned net assignments."""

from collections import defaultdict, deque

LAYERS = ("met1", "via1", "met2", "via2", "met3")


def _touch(a, b):
    i, j = LAYERS.index(a["layer"]), LAYERS.index(b["layer"])
    if abs(i-j) > 1 or (i == j and i % 2):
        return False
    x, y, u, v = a["bounds_nm"]
    p, q, r, s = b["bounds_nm"]
    dx, dy = min(u, r) - max(x, p), min(v, s) - max(y, q)
    # Edge abutment conducts on one mask. A cut must overlap the metal.
    return min(dx, dy) >= 0 if i == j else min(dx, dy) > 0


def _graph(top, tech):
    layers = {tech.layers[k]: k for k in LAYERS}
    shapes = {}
    for i, polygon in enumerate(top.get_polygons(depth=0)):
        layer = layers.get((polygon.layer, polygon.datatype))
        if not layer:
            continue
        bounds = [round(v) for point in polygon.bounding_box() for v in point]
        x, y, u, v = bounds
        if abs(polygon.area() - (u-x)*(v-y)) > .01:
            raise ValueError("channel tracing requires rectangular top-cell wires and cuts")
        shapes[f"top-p{i}"] = dict(layer=layer, bounds_nm=bounds)
    edges = {k: [] for k in shapes}
    active = []
    for k in sorted(shapes, key=lambda key: shapes[key]["bounds_nm"]):
        left = shapes[k]["bounds_nm"][0]
        active = [p for p in active if shapes[p]["bounds_nm"][2] >= left]
        for p in active:
            if _touch(shapes[k], shapes[p]):
                edges[k].append(p)
                edges[p].append(k)
        active.append(k)
    return shapes, edges


def _path(edges, start, end):
    previous, queue = {start: None}, deque([start])
    while end not in previous:
        node = queue.popleft()
        for neighbor in edges[node]:
            if neighbor not in previous:
                previous[neighbor] = node
                queue.append(neighbor)
    path = []
    while end:
        path.append(end)
        end = previous[end]
    return path[::-1]


def trace(top, tech, route):
    """Find physical components first. Then locate the planned trunk and riser endpoints."""
    shapes, edges = _graph(top, tech)
    owner, components = {}, []
    for key in shapes:
        if key in owner:
            continue
        index = len(components)
        nodes, todo = [], [key]
        while todo:
            k = todo.pop()
            if k in owner:
                continue
            owner[k] = index
            nodes.append(k)
            todo.extend(edges[k])
        components.append(dict(shapes=nodes, labels=[], planned_nets=[]))

    names = defaultdict(dict)
    locations = {"labels": defaultdict(set), "planned_nets": defaultdict(set)}
    issues = []
    by_layer = defaultdict(list)
    for key, shape in shapes.items():
        by_layer[shape["layer"]].append((key, shape["bounds_nm"]))

    def locate(net, layer, x, y, label=False):
        for key, (a, b, c, d) in by_layer[layer]:
            if a <= x <= c and b <= y <= d:
                i = owner[key]
                field = "labels" if label else "planned_nets"
                if net not in components[i][field]:
                    components[i][field].append(net)
                names[i].setdefault(net, key)
                locations[field][net].add(i)
                return
        issues.append(dict(kind="missing_contact", net=net, layer=layer, point_nm=[x, y]))

    for label in top.labels:
        if (label.layer, label.texttype) == tech.layers["label"]:
            locate(label.text, "met2", *(round(v) for v in label.origin), label=True)
    for net, (left, right, y, _) in route["trunks_nm"].items():
        detail = route.get("detail", {}).get(net)
        if detail:
            for layer, path in detail["paths_nm"]:
                for x, cy in path:
                    locate(net, layer, x, cy)
        else:
            locate(net, "met2", (left+right)//2, y)
        for upper, x, py, _ in route["pins_nm"][net]:
            locate(net, "met3", x, route["height_nm"]-py if upper else py)
    for i, points in names.items():
        component = components[i]
        if len(component["labels"]) > 1 or len(component["planned_nets"]) > 1:
            # Prefer an actual label-to-label path when both ends have pins.
            ends = component["labels"] if len(component["labels"]) > 1 else component["planned_nets"]
            for other in ends[1:]:
                path = _path(edges, points[ends[0]], points[other])
                issues.append(dict(kind="short", nets=[ends[0], other], path=path))
        elif len(points) > 1:
            issues.append(dict(kind="label_mismatch", nets=sorted(points), component=i))
    # A swapped label is a binding error. Infer a break only if labels
    # or expected metal endpoints independently span multiple components.
    opens = {net: sorted(indices) for group in locations.values()
             for net, indices in group.items() if len(indices) > 1}
    for net, indices in opens.items():
        issues.append(dict(kind="open", net=net, components=indices))
    for net in sorted(route["ports_nm"].keys() - locations["labels"].keys()):
        issues.append(dict(kind="missing_label", net=net))
    return dict(scope="top-cell M1 through M3", shapes=shapes, components=components, issues=issues)
