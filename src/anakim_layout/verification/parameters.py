"""Enumerate physical choices in Anakim's finite collection grids and audit release coverage."""

from collections import defaultdict
import csv
from functools import lru_cache
from hashlib import sha256
from itertools import product
from math import isclose, radians
import json

import gdstk

from anakim_layout import circuit, reference
from anakim_layout.devices.mos import centroid_half, transistor
from anakim_layout.tech import ICS55, TECHS


@lru_cache
def _ics55_widths(root):
    """Use the finer measured width grid only on families in the published additions."""
    result = {}
    for phase in circuit.PHASES:
        folder = root / "data/releases" / phase
        if not (folder / "manifest.json").is_file():
            continue
        manifest = json.loads((folder / "manifest.json").read_text())
        campaigns = manifest.get("extension", {}).get("campaigns", {})
        names = set()
        for name in ("reliability", "strict_switches", "balance55"):
            path = f"configs/spaces/{name}.json"
            if path not in campaigns:
                continue
            data = (root / path).read_bytes()
            if sha256(data).hexdigest() != manifest["benches"][path]:
                raise ValueError(f"changed sizing campaign {path}")
            campaign = json.loads(data)
            if ICS55.name in campaign["pdks"]:
                names.update(campaign["circuits"])
        if not names:
            continue
        curves = folder / "device_curves.csv"
        if sha256(curves.read_bytes()).hexdigest() != manifest["sha256"][curves.name]:
            raise ValueError(f"changed device curves in {phase}")
        sizes = defaultdict(set)
        with curves.open(newline="") as stream:
            for row in csv.DictReader(stream):
                if row["pdk"] == ICS55.name:
                    if row["size_unit"] != ICS55.size_unit or int(row["length_nm"]) != ICS55.length:
                        raise ValueError(f"wrong ICsprout55 curve geometry in {phase}")
                    sizes[row["model"]].add(int(row["size"]))
        models = json.loads((root / "configs/pdks/icsprout55.json").read_text())["models"]
        widths = sorted(sizes[models["nmos"]])
        if widths != list(range(200, 1001, 10)) or set(widths) != sizes[models["pmos"]]:
            raise ValueError(f"incomplete ICsprout55 characterization in {phase}")
        result.update(dict.fromkeys(names, widths))
    return result


@lru_cache
def _config(name):
    return json.loads((circuit.ANAKIM / "configs/spaces" / f"{name}.json").read_text())


@lru_cache
def _bias_values(category, name, pdk):
    """The release samples vb continuously. Only some DUTs use it in a drawn resistor."""
    values = sorted({d.sizes["vb"] for d in circuit.released(category, {name}, {pdk})})
    low, high = (_config("icsprout55")["bias_vdd"] if pdk == "icsprout55"
                 else _config("transient")["bias_vdd"][pdk])
    if not values or not all(low <= value <= high for value in values):
        raise ValueError(f"invalid released bias values for {name} on {pdk}")
    return values


def axes(name, pdk, *, preview=False):
    """A MOS width and its allowed multiplicities are one axis, never two independent axes."""
    graph = circuit.graph(name)
    if not preview and name in circuit.graphs() and (name, pdk) not in circuit.release_cells():
        raise ValueError(f"no released sizing for {name} on {pdk}")
    if name in circuit.pending_templates() and name in circuit.blocks() and pdk != "sky130":
        raise ValueError(f"no template for {name} on {pdk}")
    cat = graph["class"]
    pilot = _config(f"ota_5t/{pdk}")
    if pdk in TECHS and pilot["size_unit"] != TECHS[pdk].size_unit:
        raise ValueError(f"{pdk} size unit differs from the pilot grid")
    widths = pilot["pilot_sizes"]
    if pdk == ICS55.name:
        widths = _ics55_widths(circuit.ANAKIM).get(name, widths)
    collection = _config("collection")
    if cat == "ota":
        options = [(width, 1) for width in widths]
        if name in collection["topologies"]["ota"]:
            options += [(max(widths), m) for m in collection["ota_max_size_multipliers"]]
        return {(key, "m" + key): options for key in ("inp", "mir", "tail")}
    scale = _config("scale")
    if cat in scale["classes"] or name in circuit.modules():
        grid = {"rk": scale["rk_kohm"]}
    elif cat in collection["topologies"]:
        grid = _config("transient")["classes"][cat]["grid"]
    else:
        cfg = _config("phase5-v3")
        # The imported response circuits and charge pump have only MOS size axes.
        grid = cfg["grids"].get(cat, cfg["classes"].get(cat, {}).get("grid", {}))

    # Ideal sources and external components have no geometry. Keep only
    # variables used by a drawn instance, including expressions on R and C.
    fields, mos_sizes = set(), set()
    for inst, d in graph["instances"].items():
        if "model" in d:
            mos_sizes.add(d["size"])
            if isinstance(d.get("multiplicity"), str):
                fields.add(d["multiplicity"])
        elif not circuit.left_out_reason(name, inst):
            expr = " ".join(d["definition"].split()[3:])
            fields.update(circuit.passive_fields(expr))
    if "vb" in fields:
        grid = dict(grid, vb=_bias_values(cat, name, pdk))
    return {(key,): [(v,) for v in (widths if key in mos_sizes else grid[key])]
            for key in sorted(fields | mos_sizes)}


def extremes(grid):
    """Keep each axis intact, including linked width and multiplicity choices."""
    return {axis: list(dict.fromkeys((min(options), max(options)))) for axis, options in grid.items()}


def combinations(name, pdk, *, extremes_only=False, preview=False):
    grid = axes(name, pdk, preview=preview)
    if extremes_only:
        grid = extremes(grid)
    keys = [k for axis in grid for k in axis]
    for selection in product(*grid.values()):
        yield dict(zip(keys, (v for pair in selection for v in pair), strict=True))


def release_map(category, pdks, selected=None):
    """Validate every release design and group by its exact mask inputs."""
    names = {n for n, cat in circuit.topologies().items() if cat == category}
    if selected is not None:
        names &= set(selected)
    grids = {(n, p): axes(n, p) for n, p in circuit.selected_cells(names, pdks)}
    groups = defaultdict(lambda: defaultdict(list))
    for d in circuit.released(category, names, pdks):
        name, pdk = key = d.topology, d.pdk
        c = circuit.load(name, pdk, d.sizes)
        reference.check_instances(c)
        sizes = {}
        for axis, options in grids[key].items():
            values = tuple(d.sizes[k] for k in axis)
            if values not in options:
                raise ValueError(f"{key} {axis} outside grid: {values}")
            sizes.update(zip(axis, values))
        reduced = circuit.load(name, pdk, sizes)
        if (c.mos, c.passives, c.ports) != (reduced.mos, reduced.passives, reduced.ports):
            raise ValueError(f"{key} lost physical parameters for {d.design_id}")
        groups[key][tuple(sizes.values())].append(d.design_id)
    if groups.keys() != grids.keys():
        raise ValueError(f"missing release entries for {grids.keys() - groups.keys()}")
    for key, group in groups.items():
        expected = circuit.release_cells()[key]
        if sum(map(len, group.values())) != expected:
            raise ValueError(f"expected {expected} designs for {key}")
    return {key: dict(value) for key, value in groups.items()}


def fast_lvs_supported(name):
    """The in-process comparator handles the original small amplifier networks."""
    category = circuit.graph(name)["class"]
    return category in ("opamp", "ldo") and name in _config("collection")["topologies"][category]


def _check_channels(cell, tech, mos):
    """Measure gate crossings, including the two nested strips of an isolated AB half."""
    def polygons(name):
        layer, datatype = tech.layers[name]
        return cell.get_polygons(layer=layer, datatype=datatype)

    poly = polygons("poly")
    if tech.fin_pitch:
        poly = gdstk.boolean(poly, polygons("gcut"), "not", precision=.001)
    gates = gdstk.boolean(polygons("diff"), poly, "and", precision=0.001)
    if len(gates) != mos.fingers:
        raise ValueError(f"wrong finger count for {mos.name} in {cell.name}")
    height = mos.width * (tech.fin_pitch or 1)
    for gate in gates:
        (x0, y0), (x1, y1) = gate.bounding_box()
        if (round(1000 * (x1 - x0)), round(1000 * (y1 - y0))) != (tech.length, height):
            raise ValueError(f"wrong channel dimensions for {mos.name} in {cell.name}")
        if tech.fin_pitch:
            # Measure every crossing. ACTIVE height alone cannot detect a missing fin.
            fins = gdstk.boolean(gate, polygons("fin"), "and", precision=.001)
            inset = (tech.fin_pitch - tech.mos.fin_width) // 2
            actual = sorted((round((b - y0) * 1000), round((d - b) * 1000), round((c - a) * 1000))
                            for (a, b), (c, d) in (f.bounding_box() for f in fins))
            expected = [(inset + i * tech.fin_pitch, tech.mos.fin_width, tech.length) for i in range(mos.width)]
            if actual != expected:
                raise ValueError(f"wrong fin count or dimensions for {mos.name} in {cell.name}")


def check_readback(c, tech, path, geometry):
    """Check the exported hierarchy, labels and the placement of every MOS finger group."""
    lib = gdstk.read_gds(str(path))
    top, = lib.top_level()
    if top.name != c.topology.upper() or lib.precision != 1e-9 or lib.unit != 1e-6:
        raise ValueError("wrong top cell or database units")
    if sorted(label.text for label in top.labels) != c.ports or sorted(geometry["ports_nm"]) != c.ports:
        raise ValueError("wrong port labels")
    for label in top.labels:
        if (label.layer, label.texttype) != tech.layers["label"] or tuple(
                round(v * 1000) for v in label.origin) != tuple(geometry["ports_nm"][label.text]):
            raise ValueError(f"wrong contact for {label.text}")
    devices = {m.name: m for m in c.mos}
    halves = {}
    for pair in geometry["symmetry_pairs"]:
        if pair.get("pattern") in ("ABBA", "ABBA/BAAB"):
            a, b = devices[pair["left"]], devices[pair["right"]]
            if (a.kind, a.b, a.width, a.fingers) != (b.kind, b.b, b.width, b.fingers) or a.g == b.g:
                raise ValueError(f"unequal centroid pair {a.name}, {b.name}")
            halves[a.name] = halves[b.name] = centroid_half(
                tech, a.kind, a.width, a.fingers, a.s == b.s, alternating=pair["pattern"] == "ABBA/BAAB")
    refs = defaultdict(list)
    measured = set()
    passives = {p.name: p for p in c.passives}
    drawn = defaultdict(float)
    for ref, rec in zip(top.references, geometry["instances"], strict=True):
        x, y = (round(v * 1000) for v in ref.origin)
        if (ref.cell_name, x, y, ref.x_reflection) != (rec["cell"], rec["x_nm"], rec["y_nm"], rec["mirrored"]):
            raise ValueError(f"wrong reference for {rec['name']}")
        if not isclose(ref.rotation, radians(rec["rotation_deg"])) or ref.magnification != 1:
            raise ValueError(f"wrong transform for {rec['name']}")
        name = rec["name"]
        refs[name].append(ref)
        if x % tech.grid or y % tech.grid:
            raise ValueError(f"off-grid origin for {rec['name']}")
        m = devices.pop(name, None)
        if m:
            cell = halves.get(m.name) or transistor(tech, m.kind, m.width, m.fingers)
            if ref.cell_name != cell.name:
                raise ValueError(f"wrong MOS dimensions for {m.name}")
            if tech.fin_pitch and (rec.get("nfin"), rec.get("fingers")) != (m.width, m.fingers):
                raise ValueError(f"wrong fin or finger metadata for {m.name}")
            if ref.cell_name not in measured:
                _check_channels(ref.cell, tech, m)
                measured.add(ref.cell_name)
        elif name in passives and rec.get("kind") == passives[name].kind:
            drawn[name] += rec["drawn"]
        elif not name.endswith("_TAP") or not ref.cell_name.startswith(("ring_", "isolated_")):
            raise ValueError(f"unexpected device {name}")
    if devices:
        raise ValueError(f"missing devices {sorted(devices)}")
    for name, part in passives.items():
        if not abs(drawn[name] / part.value - 1) <= .01:
            raise ValueError(f"missing or incorrect passive {name}")
    _check_symmetry(c, tech, top, refs, geometry["symmetry_pairs"], halves)
    (x0, y0), (x1, y1) = top.bounding_box()
    if (round((x1 - x0) * 1000), round((y1 - y0) * 1000)) != (geometry["width_nm"], geometry["height_nm"]):
        raise ValueError("wrong bounding box")


def _check_symmetry(c, tech, top, refs, pairs, halves):
    """Check reflection of the entire cell and actual MOS access cuts in the exported GDS."""
    if not pairs and not any(ref.rotation for ref in top.references):
        return
    devices = {m.name: m for m in c.mos}
    vias = set()
    for polygon in top.polygons:
        if (polygon.layer, polygon.datatype) == tech.layers["via2"]:
            (x0, y0), (x1, y1) = polygon.bounding_box()
            vias.add((round(500 * (x0 + x1)), round(500 * (y0 + y1))))
    for pair in pairs:
        axis = pair["axis_nm"]
        a, b = pair["left"], pair["right"]
        # Split capacitors can contribute several pairs with the same names.
        if a == b or not refs[a] or not refs[b]:
            raise ValueError(f"missing reference for pair {a}, {b}")
        left, right = refs[a].pop(0), refs[b].pop(0)
        x, y = (round(v * 1000) for v in left.origin)
        rx, ry = (round(v * 1000) for v in right.origin)
        if (axis % tech.grid or x >= axis or x + rx != 2 * axis or y != ry
                or left.cell_name != right.cell_name or left.x_reflection == right.x_reflection
                or left.rotation != 0 or not isclose(right.rotation, radians(180))):
            raise ValueError(f"asymmetric references for {a}, {b}")
        if a not in devices:
            continue
        m = devices[a]
        cell = halves.get(a) or transistor(tech, m.kind, m.width, m.fingers)
        for terminal, pin in cell.pins.items():
            cy = y - pin.y if left.x_reflection else y + pin.y
            columns = pin.slots if pin.slots is not None else range(cell.slots)
            xs = (x + tech.pitch + col * tech.slot for col in columns)
            access = [((cx, cy) in vias, (2 * axis - cx, cy) in vias) for cx in xs]
            if ((True, True) not in access or any(west != east for west, east in access)
                    or pin.slots is not None and not all(west for west, _ in access)):
                raise ValueError(f"asymmetric {terminal} access for {a}, {b}")
    if any(ref.rotation for group in refs.values() for ref in group):
        raise ValueError("unpaired reflected reference")
