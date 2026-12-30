"""Compare checked GDS objects in a parent block's lower-left coordinate frame."""

from math import degrees

from anakim_layout import actions

FIELDS = ("lock_baseline", "fixed_ports", "port_windows_nm", "locked_groups", "routing_keepouts")
LAYERS = ("met2", "via2", "met3")


def _coordinates(values, counts, grid):
    if (not isinstance(values, list) or len(values) not in counts
            or any(type(x) is not int or not 0 <= x < 2**32 or x % grid for x in values)):
        raise ValueError(f"expected nonnegative integer nm on the {grid} nm grid")
    if len(values) == 4 and (values[0] >= values[2] or values[1] >= values[3]):
        raise ValueError("empty or reversed rectangle")
    if len(values) == 2 and values[0] > values[1]:
        raise ValueError("reversed port interval")


def validate(options, network, tech):
    if options.get("lock_baseline", "short") not in ("compact", "short"):
        raise ValueError("lock_baseline must be compact or short")
    for key in ("fixed_ports", "locked_groups"):
        names = options.get(key, [])
        if (not isinstance(names, list) or not all(isinstance(n, str) and n for n in names)
                or len(set(names)) != len(names)):
            raise ValueError(f"expected distinct names in {key}")
    fixed = set(options.get("fixed_ports", []))
    windows = options.get("port_windows_nm", {})
    if not isinstance(windows, dict) or fixed.intersection(windows):
        raise ValueError("use one window or a fixed position per port")
    if unknown := (fixed | windows.keys()) - set(network.ports):
        raise ValueError(f"unknown ports {sorted(unknown)}")
    for window in windows.values():
        _coordinates(window, (2, 4), tech.grid)
    keepouts = options.get("routing_keepouts", [])
    if not isinstance(keepouts, list):
        raise ValueError("expected a list of routing keepouts")
    for box in keepouts:
        if (not isinstance(box, dict) or box.keys() != {"layer", "rect_nm"} or box["layer"] not in LAYERS):
            raise ValueError("each routing keepout needs a met2, via2 or met3 layer and rect_nm")
        _coordinates(box["rect_nm"], (4,), tech.grid)


def measure(scene):
    """Use actual references and labels. Scene already matched each channel polygon to its plan."""
    x0, y0, x1, y1 = scene.bounds
    tech = scene.frame.tech
    ports, groups = {}, {}
    for label in scene.top.labels:
        name = label.text
        x, y = (round(v) for v in label.origin)
        if (name in ports or [x, y] != scene.route["ports_nm"].get(name)
                or (label.layer, label.texttype) != tech.layers["label"]):
            raise ValueError(f"wrong GDS port {name}")
        left, right, cy, w = scene.route["trunks_nm"][name]
        detail = scene.route.get("detail", {}).get(name)
        if detail:
            # The first or last segment can turn immediately at a fixed exit.
            # Read back the actual M2 under this label, never the old centre.
            boxes = [p.bounding_box() for i, p in enumerate(scene.top.polygons)
                     if scene.nets[f"top-p{i}"] == name and (p.layer, p.datatype) == tech.layers["met2"]]
            if not any(a <= x-tech.riser_end and b <= y-w//2 and c >= x+tech.riser_end and d >= y+w//2
                       for (a, b), (c, d) in boxes):
                raise ValueError(f"missing local landing for {name}")
        if not left < x < right or (cy != y and not detail):
            raise ValueError(f"missing metal at port {name}")
        # Some cell margins put labels farther than one riser end from the
        # outline. Clip to real M2, including when a short trunk ends nearby.
        access = [max(x - tech.riser_end, left) - x0, y - w//2 - y0,
                  min(x + tech.riser_end, right) - x0, y + w//2 - y0]
        ports[name] = dict(side="west" if x-x0 < x1-x else "east", layer="met2",
                           point_nm=[x-x0, y-y0], access_nm=access)
    if ports.keys() != scene.route["ports_nm"].keys():
        raise ValueError("missing GDS port")
    bindings = scene.frame.plan["placement"]["mim_bottom"]
    for key, group in scene.groups.items():
        groups[key] = dict(row=group["row"], members={},
                           mim_bottom={n: bindings[n] for n in group["members"] if n in bindings})
    for item, ref in zip(scene.refs, scene.top.references, strict=True):
        x, y = (round(v) for v in ref.origin)
        groups[item["group"]]["members"][item["member"]] = dict(
            cell=ref.cell_name, point_nm=[x-x0, y-y0], mirrored=ref.x_reflection,
            rotation_deg=round(degrees(ref.rotation)))
    return dict(outline=dict(origin_nm=[x0, y0], size_nm=[x1-x0, y1-y0]), ports=ports, groups=groups)


def _delta(before, after):
    return [b-a for a, b in zip(before, after, strict=True)]


def _change(before, after):
    change = dict(before=before, after=after)
    if before and after:
        if "point_nm" in before:
            change["delta_nm"] = _delta(before["point_nm"], after["point_nm"])
        else:
            left, right = before["members"], after["members"]
            change["delta_nm"] = {k: _delta(left[k]["point_nm"], right[k]["point_nm"])
                                  for k in sorted(left.keys() & right.keys())}
    return change


def compare(before, after):
    """Always include ports. Suppress unchanged groups in large arrays."""
    a, b = before["outline"], after["outline"]
    result = dict(outline=dict(before=a, after=b, delta_nm=_delta(a["size_nm"], b["size_nm"])))
    for kind in ("ports", "groups"):
        left, right = before[kind], after[kind]
        result[kind] = {k: _change(left.get(k), right.get(k)) for k in sorted(left.keys() | right.keys())
                        if kind == "ports" or left.get(k) != right.get(k)}
    return result


def bind(options, baseline, candidate):
    """Resolve the requested identities once, including every occurrence of split devices."""
    groups = baseline["groups"]
    selected = set(options.get("locked_groups", []))
    if unknown := selected - groups.keys():
        raise ValueError(f"unknown baseline groups {sorted(unknown)}")
    devices = {n for gid in selected for n in groups[gid]["members"] if not n.endswith("_TAP")}
    selected.update(k for k, g in groups.items() if devices.intersection(g["members"]))
    names = set(options.get("fixed_ports", [])) | options.get("port_windows_nm", {}).keys()
    return dict(candidate=candidate, groups={k: groups[k] for k in sorted(selected)},
                ports={n: baseline["ports"][n] for n in sorted(names)})


def conflict(manifest, spec, action, changes):
    """Prune direct edits only. Indirect shifts are measured after rerouting."""
    if "locks" not in manifest:
        return
    locks = manifest["locks"]
    if action["action"] == "set_port_side" and action["net"] in locks["ports"]:
        net = action["net"]
        expected = locks["ports"][net]["side"]
        if action["side"] != expected:
            return actions.ActionError("locked port", target=net, expected=expected, actual=action["side"])
    if action["action"] == "widen_trunk":
        for net in manifest["constraints"].get("fixed_ports", []):
            if changes["trunk_multipliers"].get(net) != spec["trunk_multipliers"].get(net):
                return actions.ActionError("locked port metal", target=net)
    fixed = locks["groups"]
    if not fixed:
        return
    if action["action"] == "shift_upper" and action["slots"]:
        for group in spec["upper"]:
            if group["id"] in fixed:
                return actions.ActionError("locked upper group", target=group["id"])
    for row in ("lower", "upper"):
        if row in changes:
            for old, new in zip(spec[row], changes[row], strict=True):
                if old["id"] in fixed and old != new:
                    return actions.ActionError("locked group", target=old["id"])
    if "mim_bottom" in changes:
        for gid, group in fixed.items():
            for net in group["mim_bottom"]:
                if spec["mim_bottom"].get(net) != changes["mim_bottom"].get(net):
                    return actions.ActionError("locked plate binding", target=gid)


def _fits(before, after, window):
    if window is None:
        return before == after
    if before["side"] != after["side"] or before["layer"] != after["layer"]:
        return False
    if len(window) == 2:
        x, y = after["point_nm"]
        return x == before["point_nm"][0] and window[0] <= y <= window[1]
    a, b, c, d = after["access_nm"]
    return a <= window[0] and b <= window[1] and c >= window[2] and d >= window[3]


def violations(manifest, scene):
    actual = measure(scene)
    locks, options = manifest["locks"], manifest["constraints"]
    errors = []
    for name, before in locks["ports"].items():
        after = actual["ports"][name]
        window = options.get("port_windows_nm", {}).get(name)
        if not _fits(before, after, window):
            errors.append(dict(rule="fixed_port" if window is None else "port_window", target=name,
                               window_nm=window, **_change(before, after)))
    for gid, before in locks["groups"].items():
        after = actual["groups"].get(gid)
        if before != after:
            errors.append(dict(rule="locked_group", target=gid, **_change(before, after)))
    # Top-level channel shapes are rectangles, verified by exact mask matching.
    x0, y0 = actual["outline"]["origin_nm"]
    for index, obstacle in enumerate(options.get("routing_keepouts", [])):
        layer = obstacle["layer"]
        x, y, right, top = obstacle["rect_nm"]
        for i, polygon in enumerate(scene.top.polygons):
            if (polygon.layer, polygon.datatype) != scene.frame.tech.layers[layer]:
                continue
            (a, b), (c, d) = polygon.bounding_box()
            overlap = [max(x, round(a)-x0), max(y, round(b)-y0),
                       min(right, round(c)-x0), min(top, round(d)-y0)]
            if overlap[0] < overlap[2] and overlap[1] < overlap[3]:
                shape = f"top-p{i}"
                errors.append(dict(rule="routing_keepout", target=scene.nets[shape], shape=shape,
                                   layer=layer, keepout=index, overlap_nm=overlap))
    return errors
