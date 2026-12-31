"""Versioned records for replaying one selected floorplan without a new search."""

from collections import Counter
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
import re

import gdstk

from anakim_layout import circuit, placement as p
from anakim_layout.tech import Tech

VERSION = 2


def _json(value):
    # Compare JSON types exactly. In particular True, 1 and 1.0 are different.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return sha256(_json(value).encode()).hexdigest()


def inputs(design, network, tech, source_sha256, model_revision, common_centroid, short_wires, *,
           refine_wires=False):
    """Pin electrical inputs as well as dimensions, even for equal-size releases."""
    return dict(phase=design.phase, design_id=design.design_id, topology=network.topology,
                category=network.category, pdk=tech.name, sizes=dict(network.sizes),
                ports=list(network.ports), left_out=dict(network.left_out), source_sha256=source_sha256,
                graph_sha256=_digest(circuit.graph(network.topology)), model_revision=model_revision,
                tech_sha256=_digest(asdict(tech)), gdstk=gdstk.__version__,
                common_centroid=common_centroid, short_wires=short_wires or refine_wires,
                **({"refine_wires": True} if refine_wires else {}))


def _group_id(topology, block, occurrence=0):
    # Hierarchical device names distinguish banks sharing a tap name. Physical
    # order and cell variants can change without renaming their logical group.
    members = sorted(name for name, *_ in block.cells)
    return _digest([topology, block.bank, members, occurrence])


def _groups(topology, blocks):
    counts = Counter()
    for block in blocks:
        key = _group_id(topology, block)
        index = counts[key]
        counts[key] += 1
        yield dict(id=_group_id(topology, block, index) if index else key, occurrence=index,
                   bank=list(block.bank) if block.bank else None,
                   members=[name for name, *_ in block.cells],
                   cells=[cell.name for _, cell, *_ in block.cells],
                   pairs=[asdict(pair) for pair, _ in block.pairs])


def recipe(network: circuit.Circuit, selected: p.RoutedPlan) -> dict:
    """Return detached JSON data. Split capacitors have one ID per occurrence."""
    blocks = selected.lower + selected.upper
    groups = list(_groups(network.topology, blocks))
    split = len(selected.lower)
    spec = dict(array=selected.array, lower=groups[:split], upper=groups[split:],
                offset_nm=selected.offset_nm, trunk_multipliers=dict(selected.trunk_multipliers),
                mim_bottom={k: v for block in blocks for k, v in block.mim_bottom.items()})
    # Leave unedited version 1 records byte-identical.
    if selected.port_sides:
        spec["port_sides"] = dict(selected.port_sides)
    if selected.stage_order:
        spec["stage_order"] = list(selected.stage_order)
    if selected.route_options:
        spec["route_options"] = json.loads(_json(selected.route_options))
    if selected.alternating:
        spec["alternating"] = True
    return spec


def alternating_recipe(network, tech, selected):
    """Keep the chosen bank order, offset and passive variants for a two-row comparison."""
    if selected.array or selected.route_options:
        raise ValueError("start with a straight general floorplan")
    spec = recipe(network, selected)
    pairs = p.match_block(network)
    nested = {b.bank: b for b in p._banks(network.mos, tech, pairs, alternating=True)}
    devices = {m.name: m for m in network.mos}
    for side, blocks in (("lower", selected.lower), ("upper", selected.upper)):
        for i, block in enumerate(blocks):
            if block.bank:
                bank = nested[block.bank]
                names = spec[side][i]["members"][1:]
                if names != [name for name, *_ in bank.cells[1:]]:
                    bank = p._ordered_bank(tech, bank, devices, names, alternating=True)
                spec[side][i], = _groups(network.topology, [bank])
    spec["alternating"] = True
    return spec


def _general_groups(network, tech, spec, common_centroid):
    """Derive the full set of expected groups before applying the saved order."""
    requested = spec["lower"] + spec["upper"]
    by_id = {g["id"]: g for g in requested}
    if len(by_id) != len(requested):
        raise ValueError("duplicate group in plan")

    def matches(block):
        group = by_id.get(_group_id(network.topology, block))
        return (group is not None and group["cells"] == [cell.name for _, cell, *_ in block.cells]
                and group["members"] == [name for name, *_ in block.cells])

    pairs = p.match_block(network, common_centroid=common_centroid)
    alternating = spec.get("alternating", False)
    if alternating and not any(pair.common_centroid for pair in pairs):
        raise ValueError("alternating rows require a common-centroid pair")
    devices = {m.name: m for m in network.mos}
    blocks = []
    for bank in p._banks(network.mos, tech, pairs, alternating=alternating):
        if not matches(bank):
            group = by_id.get(_group_id(network.topology, bank))
            if group is None:
                raise ValueError(f"unknown or missing bank for {bank.bank}")
            bank = p._ordered_bank(tech, bank, devices, group["members"][1:], alternating=alternating)
        blocks.append(bank)
    for variants in p._passive_groups(network, tech, pairs):
        # One process-derived variant must serve all copies of this kind and value.
        parts = next((parts for parts in variants if matches(parts[0])), None)
        if not parts:
            raise ValueError(f"unknown or missing passive group {variants[0][0].cells[0][0]}")
        blocks.extend(parts)

    bindings = spec["mim_bottom"]
    plates = {}
    for name, choices in p._plate_choices(network, tech, blocks).items():
        choice = next((b for b in choices if b.mim_bottom.items() <= bindings.items()), None)
        if choice is None:
            raise ValueError(f"invalid MIM binding for {name}, expected one of {[b.mim_bottom for b in choices]}")
        plates[name] = choice

    catalog = {}
    for group, block in zip(_groups(network.topology, blocks), blocks, strict=True):
        catalog[group["id"]] = plates[block.cells[0][0]] if block.mim_bottom else block
    if by_id.keys() != catalog.keys():
        raise ValueError("plan groups differ from sized circuit")
    return tuple(tuple(catalog[g["id"]] for g in spec[side]) for side in ("lower", "upper"))


def array_stages(network):
    """Return numbered stages and their original position among fixed groups."""
    slices, parts = p._array_slices(network)
    stages = [key for key in slices if re.search(r"\d+$", key)]
    owners = {device.name: key for key, group in slices.items() for device in (*group, *parts[key])}
    return stages, list(slices), owners


def stage_ranks(stage_info, order):
    """Return one rank per device. All blocks in a stage must move together."""
    stages, original, owners = stage_info
    if not isinstance(order, list) or sorted(order) != sorted(stages):
        raise ValueError("invalid array stage permutation")
    ranks = dict(zip(stages, order, strict=True))
    positions = {ranks.get(key, key): i for i, key in enumerate(original)}
    return {device: positions[key] for device, key in owners.items()}


def _array_groups(network, tech, spec, common_centroid):
    # First place all blocks with the original row balancing and resistor
    # variant. A stage permutation can only reorder complete slices on both rows.
    requested = spec["lower"] + spec["upper"]
    ranks = None
    if "stage_order" in spec:
        info = array_stages(network)
        if spec["stage_order"] == info[0]:
            raise ValueError("redundant array stage permutation")
        ranks = stage_ranks(info, spec["stage_order"])
    for lo, hi in p._array_groups(network, tech, common_centroid):
        if ranks is not None:
            def rank(block):
                return next(ranks[name] for name, *_ in block.cells if name in ranks)

            lo, hi = (tuple(sorted(row, key=rank)) for row in (lo, hi))
        if len(lo) == len(spec["lower"]) and list(_groups(network.topology, lo + hi)) == requested:
            return lo, hi
    raise ValueError("unknown array placement")


def realize(network: circuit.Circuit, tech: Tech, spec: dict, *, common_centroid=True) -> p.RoutedPlan:
    """Rebuild trusted groups and reroute exactly once. No geometry is read from JSON."""
    if tech.name != network.pdk:
        raise ValueError("circuit and layout processes differ")
    try:
        array = p.uses_array(network)
        dx, widths = spec["offset_nm"], spec["trunk_multipliers"]
        if (array is not spec["array"] or (array and (widths or dx != tech.pitch or "alternating" in spec))
                or (not array and "stage_order" in spec)):
            raise ValueError("unsupported array plan")
        if not spec["lower"] or not all(isinstance(spec[side], list) for side in ("lower", "upper")):
            raise ValueError("invalid plan rows")
        staggered = bool(spec["upper"]) or array
        if (type(dx) is not int or abs(dx) >= 2**31 or
                (dx % tech.slot != tech.pitch if staggered else dx != 0)):
            raise ValueError("invalid staggered upper offset")
        sides = spec.get("port_sides", {})
        if not isinstance(widths, dict) or not isinstance(spec["mim_bottom"], dict) or not isinstance(sides, dict):
            raise ValueError("invalid plan bindings")
        # GDSII coordinates are signed 32-bit database units. The router also
        # checks net membership and the minimum width for each trunk.
        if any(type(factor) is not int or not 0 < factor * tech.trunk < 2**31 for factor in widths.values()):
            raise ValueError("invalid plan trunk width")
        if array:
            lo, hi = _array_groups(network, tech, spec, common_centroid)
        else:
            lo, hi = _general_groups(network, tech, spec, common_centroid)
        selected = p.route_plan(network, tech, lo, hi, dx, trunk_multipliers=widths, array=array,
                                port_sides=sides, stage_order=spec.get("stage_order", ()))
        if spec.get("alternating") is True:
            selected = replace(selected, alternating=True)
        if "route_options" in spec:
            from anakim_layout.local_routing import repair
            options = json.loads(_json(spec["route_options"]))
            selected = replace(selected, channel=repair(network, tech, selected, options), route_options=options)
        if _json(recipe(network, selected)) != _json(spec):
            raise ValueError("plan groups, variants or bindings differ from sized circuit")
        return selected
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("invalid placement record") from exc


def _routing(channel):
    return dict(height_nm=channel.height, tracks=channel.tracks, length_nm=channel.length,
                ports_nm={n: list(xy) for n, xy in channel.labels.items()},
                trunks_nm={n: list(span) for n, span in channel.trunks.items()},
                pins_nm={n: [list(pin) for pin in pins] for n, pins in channel.pins.items()},
                **({"detail": channel.detail} if channel.detail else {}))


def _version(spec):
    return VERSION if "route_options" in spec or "alternating" in spec else 1


def snapshot(network, selected, inputs, gds_sha256):
    """Capture the emitted geometry's recipe, resolved wiring and exact byte hash."""
    spec = recipe(network, selected)
    return dict(version=_version(spec), inputs=inputs, placement=spec,
                routing=_routing(selected.channel), gds_sha256=gds_sha256)


def header(record: dict) -> dict:
    """Check the envelope before resolving a release or interpreting any groups."""
    if (not isinstance(record, dict) or record.keys() != {"version", "inputs", "placement", "routing", "gds_sha256"}
            or type(record["version"]) is not int or not isinstance(record["placement"], dict)
            or record["version"] != _version(record["placement"])):
        raise ValueError("invalid or unsupported plan version")
    if not isinstance(record["routing"], dict):
        raise ValueError("invalid placement or routing record")
    data = record["inputs"]
    if (not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k] for k in ("pdk", "topology"))
            or not all(type(data.get(k)) is bool for k in ("common_centroid", "short_wires"))
            or ("refine_wires" in data and (data["refine_wires"] is not True or not data["short_wires"]))
            or "design_id" not in data):
        raise ValueError("invalid plan inputs")
    digests = [record["gds_sha256"]]
    if data["design_id"] is not None:
        digests.append(data["design_id"])
    for digest in digests:
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("invalid plan design ID or GDS hash")
    return data


def read(path: Path) -> dict:
    record = json.loads(path.read_text())
    header(record)
    return record


def restore(network, tech, record, expected_inputs) -> p.RoutedPlan:
    """Require the original inputs, then compare all rerouted tracks, risers and ports."""
    data = header(record)
    if _json(data) != _json(expected_inputs):
        raise ValueError("plan inputs differ from the current design, source or process")
    selected = realize(network, tech, record["placement"], common_centroid=data["common_centroid"])
    if _json(_routing(selected.channel)) != _json(record["routing"]):
        raise ValueError("replayed routing or ports differ from saved plan")
    return selected
