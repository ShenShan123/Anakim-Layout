"""Enumerate physical choices in Anakim's finite collection grids and audit release coverage."""

from collections import defaultdict
from functools import lru_cache
from itertools import product
import json
import re

import gdstk

from anakim_layout import circuit, reference
from anakim_layout.devices.mos import transistor


@lru_cache
def _config(name):
    return json.loads((circuit.ANAKIM / "configs/spaces" / f"{name}.json").read_text())


def axes(name, pdk):
    """A MOS width and its allowed multiplicities are one axis, never two independent axes."""
    graph = circuit.graphs()[name]
    cat = graph["class"]
    widths = _config(f"ota_5t/{pdk}")["pilot_sizes"]
    collection = _config("collection")
    if cat == "ota":
        options = [(width, 1) for width in widths]
        options += [(max(widths), m) for m in collection["ota_max_size_multipliers"]]
        return {(key, "m" + key): options for key in ("inp", "mir", "tail")}
    if cat in collection["topologies"]:
        grid = _config("transient")["classes"][cat]["grid"]
    else:
        cfg = _config("phase5-v3")
        grid = cfg["grids"][cat] if cat in cfg["grids"] else cfg["classes"][cat]["grid"]

    # Ideal sources and external components have no geometry. Keep only
    # variables used by a drawn instance, including expressions on R and C.
    fields, mos_sizes = set(), set()
    for inst, d in graph["instances"].items():
        if circuit.left_out_reason(name, inst):
            continue
        if "model" in d:
            mos_sizes.add(d["size"])
            if isinstance(d.get("multiplicity"), str):
                fields.add(d["multiplicity"])
        else:
            expr = " ".join(d["definition"].split()[3:])
            fields.update(re.findall(r"\b[a-zA-Z_]\w*\b", expr))
    return {(key,): [(v,) for v in (widths if key in mos_sizes else grid[key])]
            for key in sorted(fields | mos_sizes)}


def combinations(name, pdk):
    grid = axes(name, pdk)
    keys = [k for axis in grid for k in axis]
    for selection in product(*grid.values()):
        yield dict(zip(keys, (v for pair in selection for v in pair), strict=True))


def release_map(category, pdks, selected=None):
    """Validate every release design and group by its exact mask inputs."""
    names = {n for n, cat in circuit.topologies().items() if cat == category}
    if selected is not None:
        names &= set(selected)
    grids = {(n, p): axes(n, p) for n in names for p in pdks}
    groups = defaultdict(lambda: defaultdict(list))
    for d in circuit.released(category, names, pdks):
        name, pdk = key = d.topology, d.pdk
        c = circuit.load(name, pdk, d.sizes)
        reference.check_instances(c)
        if set(d.corners) != {"TT", "FF", "SS"}:
            raise ValueError(f"unexpected corner set for {d.design_id}")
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
    collection = _config("collection")
    expected = (collection["designs_per_topology_pdk"] if category in collection["topologies"]
                else _config("phase5-v3")["designs_per_cell"])
    for key, group in groups.items():
        if sum(map(len, group.values())) != expected:
            raise ValueError(f"expected {expected} designs for {key}")
    return {key: dict(value) for key, value in groups.items()}


def check_readback(c, tech, path, geometry):
    """Check the exported hierarchy, labels and the placement of every MOS finger group."""
    lib = gdstk.read_gds(str(path))
    top, = lib.top_level()
    if top.name != c.topology.upper() or lib.precision != 1e-9 or lib.unit != 1e-6:
        raise ValueError("wrong top cell or database units")
    if sorted(label.text for label in top.labels) != c.ports:
        raise ValueError("wrong port labels")
    for label in top.labels:
        if (label.layer, label.texttype) != tech.layers["label"] or tuple(
                round(v * 1000) for v in label.origin) != geometry["ports_nm"][label.text]:
            raise ValueError(f"wrong contact for {label.text}")
    (x0, y0), (x1, y1) = top.bounding_box()
    if (round((x1 - x0) * 1000), round((y1 - y0) * 1000)) != (geometry["width_nm"], geometry["height_nm"]):
        raise ValueError("wrong bounding box")
    devices = {m.name: m for m in c.mos}
    for ref, rec in zip(top.references, geometry["instances"], strict=True):
        x, y = (round(v * 1000) for v in ref.origin)
        if (ref.cell_name, x, y, ref.x_reflection) != (rec["cell"], rec["x_nm"], rec["y_nm"], rec["mirrored"]):
            raise ValueError(f"wrong reference for {rec['name']}")
        if x % tech.grid or y % tech.grid:
            raise ValueError(f"off-grid origin for {rec['name']}")
        m = devices.pop(rec["name"], None)
        if m and ref.cell_name != transistor(tech, m.kind, m.width, m.fingers).name:
            raise ValueError(f"wrong MOS dimensions for {m.name}")
    if devices:
        raise ValueError(f"missing devices {sorted(devices)}")
