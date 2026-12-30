"""Bounded edits of complete placement groups and independent requirement checks.

The parent is a worker-owned recipe. Only the action is supplied by the client.
Changes are detached JSON data for plans.realize, never changes to cached cells.
"""

from copy import deepcopy
from itertools import combinations, pairwise

from anakim_layout import matching, placement, plans


MAX_SHIFT = 8
MAX_MULTIPLE = 4
_ROWS = ("lower", "upper")
_FIELDS = {
    "swap_groups": {"groups": list},
    "shift_upper": {"slots": int},
    "set_mim_bottom": {"group": str, "net": str},
    "widen_trunk": {"net": str, "multiple": int},
    "set_bank": {"group": str, "arrangement": str},
    "set_passive_variant": {"group": str, "cell": str},
    "swap_stages": {"stages": list},
    "set_port_side": {"net": str, "side": str},
}


class ActionError(ValueError):
    """An invalid request with machine-readable targets and alternatives."""

    def __init__(self, message, **details):
        super().__init__(message)
        self.details = details


def _check_action(action):
    name = action.get("action") if isinstance(action, dict) else None
    if not isinstance(name, str) or name not in _FIELDS:
        raise ActionError("unknown action", expected=list(_FIELDS))
    fields = _FIELDS[name]
    if action.keys() != fields.keys() | {"action"}:
        raise ActionError("unexpected or missing action fields", expected=["action", *fields])
    for key, kind in fields.items():
        value = action[key]
        if type(value) is not kind or (kind is list and (
                len(value) != 2 or not all(isinstance(item, str) for item in value))):
            raise ActionError("invalid action field", target=key, expected=kind.__name__)
    return name


def _width_groups(network, selected):
    """Widen corresponding branch terminals together, including transitive matches."""
    devices = {d.name: d for d in network.mos + network.passives}
    links = {n: set() for n in selected.channel.trunks}
    for row in selected.rows:
        for pair, _ in row.pairs:
            left, right = devices[pair.left], devices[pair.right]
            keys = "ab" if pair.role == "passive" else "dgs"
            for key, other in zip(keys, keys[::-1] if pair.reverse_terminals else keys, strict=True):
                a, b = getattr(left, key), getattr(right, other)
                if a != b and not {a, b} & {"VDD", "VSS"}:
                    links[a].add(b)
                    links[b].add(a)
    seen = set()
    for net in sorted(links):
        if net in seen:
            continue
        pending, group = [net], set()
        while pending:
            n = pending.pop()
            if n not in group:
                group.add(n)
                pending.extend(links[n])
        seen.update(group)
        yield sorted(group)


def _swaps(spec):
    for side in _ROWS:
        row = spec[side]
        for i, j in combinations(range(len(row)), 2):
            a, b = row[i], row[j]
            # Version 1 numbers identical split plates in traversal order.
            # Never let a swap silently rename a different physical occurrence.
            if (a["members"] == b["members"] or
                    any(g["members"] in (a["members"], b["members"]) for g in row[i + 1:j])):
                continue
            changed = row.copy()
            changed[i], changed[j] = b, a
            yield dict(action="swap_groups", groups=[a["id"], b["id"]]), {side: changed}


def _variants(network, tech, spec, common_centroid, name):
    pairs = matching.match_block(network, common_centroid=common_centroid)
    if name == "set_bank":
        for local, arrangement in ((False, "nested"), (True, "adjacent")):
            blocks = placement._banks(network.mos, tech, pairs, local=local, force_adjacent=True)
            for group in plans._groups(network.topology, blocks):
                yield dict(group=group["id"], arrangement=arrangement), {group["id"]: group}
    else:
        for variants in placement._passive_groups(network, tech, pairs):
            for parts in variants:
                # All equal-valued copies, reflected partners and splits share one shape.
                groups = list(plans._groups(network.topology, parts))
                replacements = {g["id"]: g for g in groups}
                for group in groups:
                    yield dict(group=group["id"], cell=group["cells"][0]), replacements


def _stage_edits(network, spec):
    info = plans.array_stages(network)
    stages = info[0]
    current = spec.get("stage_order", stages)
    for i, (a, b) in enumerate(pairwise(current)):
        order = current.copy()
        order[i], order[i + 1] = b, a
        ranks = plans.stage_ranks(info, order)

        def rank(group):
            return next(ranks[n] for n in group["members"] if n in ranks)

        changed = {side: sorted(spec[side], key=rank) for side in _ROWS}
        # An empty order restores the original array record exactly.
        changed["stage_order"] = [] if order == stages else order
        yield dict(action="swap_stages", stages=[a, b]), changed


def _edits(network, tech, spec, selected, common_centroid, only=None):
    """Generate the same legal choices for the menu and the action validator."""
    if only in (None, "set_port_side"):
        for net in network.ports:
            for side in ("west", "east"):
                yield dict(action="set_port_side", net=net, side=side), {
                    "port_sides": {**spec.get("port_sides", {}), net: side}}
    if selected.array:
        if only in (None, "swap_stages"):
            yield from _stage_edits(network, spec)
        return
    if only in (None, "shift_upper") and selected.lower and selected.upper:
        for slots in [0, *(s for n in range(1, MAX_SHIFT + 1) for s in (n, -n))]:
            yield dict(action="shift_upper", slots=slots), {"offset_nm": selected.offset_nm + slots * tech.slot}
    if only in (None, "swap_groups"):
        yield from _swaps(spec)
    if only in (None, "set_mim_bottom"):
        blocks = selected.lower + selected.upper
        options = placement._plate_choices(network, tech, blocks)
        for g in spec["lower"] + spec["upper"]:
            key = g["members"][0]
            for block in options.get(key, ()):
                yield dict(action="set_mim_bottom", group=g["id"], net=block.mim_bottom[key]), {
                    "mim_bottom": {**spec["mim_bottom"], **block.mim_bottom}}
    if only in (None, "widen_trunk"):
        for nets in _width_groups(network, selected):
            factors = {n: selected.channel.trunks[n][3] // tech.trunk for n in nets}
            for multiple in range(max(factors.values()), MAX_MULTIPLE + 1):
                widths = dict(spec["trunk_multipliers"])
                if any(v != multiple for v in factors.values()):
                    widths.update(dict.fromkeys(nets, multiple))
                for net in nets:
                    yield dict(action="widen_trunk", net=net, multiple=multiple), {"trunk_multipliers": widths}
    for name in ("set_bank", "set_passive_variant"):
        if only in (None, name):
            for target, variants in _variants(network, tech, spec, common_centroid, name):
                yield dict(action=name, **target), {
                    side: [variants.get(g["id"], g) for g in spec[side]] for side in _ROWS}


def menu(network, tech, spec, *, common_centroid=True, conflict=None):
    """List concrete actions using this candidate's exact group and net IDs."""
    selected = plans.realize(network, tech, spec, common_centroid=common_centroid)
    return [request for request, changes in _edits(network, tech, spec, selected, common_centroid)
            if any(spec.get(k) != v for k, v in changes.items()) and not (conflict and conflict(request, changes))]


def apply(network, tech, spec, action, *, common_centroid=True):
    """Validate one independent edit and return a detached recipe for rerouting."""
    name = _check_action(action)
    selected = plans.realize(network, tech, spec, common_centroid=common_centroid)
    if (selected.array and name not in ("swap_stages", "set_port_side")
            or not selected.array and name == "swap_stages"):
        raise ActionError("unsupported action for this planner", target=name)
    if name == "shift_upper" and not selected.upper:
        raise ActionError("shift requires two occupied rows", target="upper")
    targets = list(_FIELDS[name])
    field = targets[-1]
    value = action[field]
    expected = []
    for request, changes in _edits(network, tech, spec, selected, common_centroid, name):
        if any(request[k] != action[k] for k in targets[:-1]):
            continue
        option = request[field]
        if option == value or (type(value) is list and option == value[::-1]):
            result = deepcopy({**spec, **changes})
            if result.get("stage_order") == []:
                del result["stage_order"]
            return result
        expected.append(option)
    target = action[targets[0]]
    if expected:
        raise ActionError(f"invalid {field}", target=target, expected=expected, actual=value)
    raise ActionError("unknown or inapplicable target", target=target)


def check_requirements(network, tech, spec, geometry, *, common_centroid=True):
    """Check read-back geometry against the sized circuit and all mandatory matches."""
    selected = plans.realize(network, tech, spec, common_centroid=common_centroid)
    if selected.array:
        slices, parts = placement._array_slices(network)
        expected = {pair for key, devices in slices.items()
                    for pair in matching.match(devices, parts[key], common_centroid=common_centroid)}
    else:
        expected = set(matching.match_block(network, common_centroid=common_centroid))
    if {pair for row in selected.rows for pair, _ in row.pairs} != expected:
        raise ValueError("realized pairs differ from required schematic matches")
    pairs, instances = [], []
    for index, row in enumerate(selected.rows):
        mates = {pair.right for pair, _ in row.pairs}
        for pair, axis in row.pairs:
            data = dict(left=pair.left, right=pair.right, role=pair.role, axis_nm=axis)
            if pair.common_centroid:
                data["pattern"] = "ABBA/BAAB" if selected.alternating else "ABBA"
            pairs.append(data)
        for name, cell, x, y in row.cells:
            flip = name in mates
            instances.append(dict(name=name, cell=cell.name, x_nm=x + (cell.slots * tech.slot if flip else 0),
                                  y_nm=selected.channel.height - y if index else y, mirrored=bool(index) ^ flip,
                                  rotation_deg=180 if flip else 0, **cell.info))
    for key, required in (("symmetry_pairs", pairs), ("instances", instances),
                          ("ports_nm", selected.channel.labels), ("mim_bottom", spec["mim_bottom"])):
        if plans._json(geometry.get(key)) != plans._json(required):
            raise ValueError(f"wrong {key} for realized plan")
    for net, side in selected.port_sides.items():
        rows = [row for row in selected.rows if row.cells]
        x = min(row.left for row in rows) + tech.riser_end if side == "west" else (
            max(row.right for row in rows) - tech.riser_end)
        if geometry["ports_nm"][net][0] != x:
            raise ValueError(f"wrong port side for {net}")
    if not selected.array:
        for nets in _width_groups(network, selected):
            if selected.trunk_multipliers.keys() & set(nets):
                widths = {selected.channel.trunks[n][3] for n in nets}
                if len(widths) > 1 or max(widths) > MAX_MULTIPLE * tech.trunk:
                    raise ValueError(f"invalid matched trunk widths for {nets}")
