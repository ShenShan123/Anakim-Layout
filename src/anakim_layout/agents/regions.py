"""Session-owned local routing actions and array stage boundaries."""

from anakim_layout import actions, local_routing as routing, plans
from .store import digest


def _stage_action(spec, stage, constraints):
    # Bind to the entire routed parent. A change on the opposite row can
    # move a boundary even when this stage's member list stays the same.
    return dict(action="route_stage", stage=stage, interface=digest([spec, stage, constraints]))


def describe(network, tech, spec, stage, constraints):
    selected = plans.realize(network, tech, spec)
    members, private, shared, bounds = routing.stage_area(network, selected, stage, tech)
    channel = selected.channel
    pins, groups = [], []
    for top, blocks in enumerate((selected.lower, selected.upper)):
        row = selected.rows[top]
        index = 0
        for block, group in zip(blocks, spec["upper" if top else "lower"], strict=True):
            offset = row.cells[index][2] - block.cells[0][2]
            index += len(block.cells)
            if not members.intersection(group["members"]):
                continue
            groups.append(group["id"])
            for net, x, y, via in block.pins:
                if net in shared:
                    pins.append(dict(net=net, layer="met2" if via else "met3",
                                     point_nm=[x+offset, channel.height-y if top else y]))
    blocked = {layer: [] for layer in routing.LAYERS}
    for net in channel.trunks:
        if net in private:
            continue
        for layer, (a, b, c, d) in channel.rectangles(net, tech):
            if routing.overlap((a, b, c, d), bounds):
                blocked[layer].append(dict(net=net, rect_nm=[max(a, bounds[0]), max(b, bounds[1]),
                                                            min(c, bounds[2]), min(d, bounds[3])]))
    x0, y0, *_ = routing.outline(selected, tech)
    for item in constraints.get("routing_keepouts", []):
        a, b, c, d = item["rect_nm"]
        rect = [a+x0, b+y0, c+x0, d+y0]
        if routing.overlap(rect, bounds):
            blocked[item["layer"]].append(dict(keepout=True, rect_nm=rect))
    info = dict(stage=stage, groups=groups, frame="gds", channel_nm=list(bounds), boundary_pins=pins,
                blocked=blocked, private_nets=sorted(private))
    if (constraints.get("local_routing") and constraints["array_edits"] and "route_options" not in spec
            and constraints.get("routing_keepouts")):
        info["action"] = _stage_action(spec, stage, constraints)
    return info


def menu(spec, constraints):
    if not constraints.get("local_routing") or "route_options" in spec or spec["array"]:
        return []
    choices = [dict(action="reinforce_supplies")]
    if any(constraints.get(k) for k in ("routing_keepouts", "fixed_ports", "port_windows_nm")):
        choices.insert(0, dict(action="route_local"))
    return choices


def apply(network, spec, action, manifest):
    constraints = manifest["constraints"]
    options = dict(keepouts=constraints.get("routing_keepouts", []))
    if action["action"] == "route_stage":
        stage = action.get("stage")
        if (not constraints.get("local_routing") or not constraints["array_edits"] or not spec["array"]
                or "route_options" in spec or stage not in plans.array_stages(network)[0]
                or action != _stage_action(spec, stage, constraints)):
            raise actions.ActionError("stale or unavailable stage interface", target=stage)
        options["stage"] = stage
    elif action not in menu(spec, constraints):
        raise actions.ActionError("local routing action unavailable", target=action["action"])
    elif action["action"] == "reinforce_supplies":
        options["supply_vias"] = True
    else:
        # Keep the baseline x. For a window, choose the nearest grid location
        # to the original height that can cover the requested access.
        ports = options["ports_nm"] = {}
        for name, pin in manifest["locks"]["ports"].items():
            x, y = pin["point_nm"]
            window = constraints.get("port_windows_nm", {}).get(name, [y, y])
            if len(window) == 2:
                low, high = window
            else:
                a, b, c, d = pin["access_nm"]
                low, high = window[3]-(d-y), window[1]+(y-b)
                if low > high or a > window[0] or c < window[2]:
                    raise actions.ActionError("window exceeds local landing", target=name)
            ports[name] = [x, min(max(low, y), high)]
    return dict(spec, route_options=options)
