"""Read one sized Anakim design and decide which devices are drawn."""

import ast
from dataclasses import dataclass, field
from functools import lru_cache
import csv
import gzip
from hashlib import sha256
import json
import math
import operator
import os
from pathlib import Path
import re

CONFIG = Path(__file__).resolve().parent / "config"
ANAKIM = Path(os.environ.get("ANAKIM_ROOT", Path.cwd().parent / "Anakim-main")).resolve()
PHASES = ("phase1", "phase5")
UNITS = {"meg": 1e6, "g": 1e9, "k": 1e3, "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}
_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
IDEAL = {"E": "behavioral source", "G": "behavioral source", "V": "ideal source", "L": "off-chip inductor",
         "K": "mutual coupling of off-chip inductors", "Q": "external bipolar device", "D": "external diode"}


@dataclass(frozen=True)
class Mos:
    name: str
    kind: str  # nmos or pmos
    d: str
    g: str
    s: str
    b: str
    width: int  # Released size per finger in the process unit (nm or fins)
    fingers: int


@dataclass(frozen=True)
class Passive:
    name: str
    kind: str  # R or C
    a: str
    b: str
    value: float  # ohm or farad


@dataclass
class Circuit:
    topology: str
    category: str
    pdk: str
    sizes: dict
    mos: list = field(default_factory=list)
    passives: list = field(default_factory=list)
    ports: list = field(default_factory=list)
    left_out: dict = field(default_factory=dict)


def net_name(name: str) -> str:
    """SPICE readers fold case, so nets are upper case everywhere. Dots mark hierarchy and become underscores."""
    return name.replace(".", "_").upper()


@lru_cache(maxsize=2048)
def _expression(expression):
    """Parse the arithmetic subset of the SPICE sizing templates once per expression."""
    text = expression.strip().strip("'")
    text = re.sub(r"(?<![\w.])(\d+\.?\d*)(meg|g|k|u|n|p|f)\b", lambda m: f"({m[1]}*{UNITS[m[2]]!r})", text)
    try:
        return ast.parse(text, mode="eval").body
    except SyntaxError as exc:
        raise ValueError(f"unsupported expression {expression!r}") from exc


def passive_fields(expression):
    """Return the size variables in a passive expression after expanding SPICE units."""
    return {node.id for node in ast.walk(_expression(expression)) if isinstance(node, ast.Name)}


def _number(node, values):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.Name):
        return values[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        return _BINARY[type(node.op)](_number(node.left, values), _number(node.right, values))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_number(node.operand, values))
    raise ValueError("unsupported operation in passive expression")


def evaluate(expression: str, values: dict) -> float:
    """Evaluate a passive value such as '0.5meg/gmu' or '2*cpf*1p/damp'."""
    value = float(_number(_expression(expression), values))
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"invalid passive value {value} for {expression!r}")
    return value


@lru_cache
def graphs() -> dict:
    out = {}
    for phase in PHASES:
        out.update(json.loads((ANAKIM / "data/releases" / phase / "graphs.json").read_text()))
    return out


@lru_cache
def scope() -> dict:
    return json.loads((CONFIG / "scope.json").read_text())


def topologies() -> dict:
    """Topology name to category, in a stable order."""
    return {name: g["class"] for name, g in sorted(graphs().items(), key=lambda x: (x[1]["class"], x[0]))}


def source_hashes(tree, names):
    """Fingerprint the selected DUTs without using any cached parser results."""
    return {name: sha256((ANAKIM / "circuits" / tree[name] / name / "dut.sp").read_bytes()).hexdigest()
            for name in names}


def changed_sources(tree, before):
    """A long sweep may overlap an update of the adjacent dataset checkout."""
    after = source_hashes(tree, before)
    return sorted(name for name in before if before[name] != after[name])


def _registry(registry: str) -> dict:
    path = ANAKIM / "configs/spaces" / registry
    if not path.exists():
        return {}
    specs = json.loads(path.read_text())["circuits"]
    return {name: spec["category"] for name, spec in specs.items()}


@lru_cache
def modules() -> dict:
    """Topologies using repeated system modules and the shared resistance grid."""
    return _registry("modules.json") | _registry("module_candidates.json")


@lru_cache
def blocks() -> dict:
    """Cores and buffered variants from the optional building-block registry."""
    return _registry("blocks.json")


@lru_cache
def pending_templates() -> dict:
    """Flat imports eligible for previews before publication of their size tables."""
    flat = _registry("git_circuits.json") | blocks()
    return {n: cat for n, cat in flat.items() if n not in graphs()}


@lru_cache
def pending_modules() -> dict:
    """Registered hierarchical sources awaiting release, outside the flat preview flow."""
    return {n: cat for n, cat in modules().items() if n not in graphs()}


@lru_cache
def pending_sources() -> dict:
    """Source audit DUTs without a released graph or preview sizing contract."""
    known = graphs().keys() | pending_templates().keys() | pending_modules().keys()
    sources = {}
    # Imports can arrive in new registries before the corresponding release.
    for path in sorted((ANAKIM / "configs/spaces").glob("*.json")):
        registry = json.loads(path.read_text())
        if not isinstance(registry, dict) or not isinstance(registry.get("circuits"), dict):
            continue
        for name, spec in registry["circuits"].items():
            if name in known or not isinstance(spec, dict):
                continue
            # New ICsprout55 variants can be registered by parent before
            # publication. They are inventory entries only, never previews.
            # The standalone bandgap campaign has its own sizing grid, no
            # parent graph and no source import. Keep it inventory-only.
            reference = (path.name == "references.json" and spec.get("category") == "bandgap"
                         and spec.get("new") is True and "parent" not in spec)
            if "source" not in spec and not reference:
                parent = spec.get("parent")
                if (spec.get("new") is not True or not isinstance(parent, str) or parent not in graphs()
                        or graphs()[parent]["class"] != spec.get("category")):
                    continue
            if sources.setdefault(name, spec["category"]) != spec["category"]:
                raise ValueError(f"conflicting categories for registered source {name}")
    return sources


@lru_cache
def graph(topology: str) -> dict:
    """Prefer the published graph. Only registered, flat templates can be previewed."""
    if topology in graphs():
        return graphs()[topology]
    category = pending_templates()[topology]
    source = ANAKIM / "circuits" / category / topology / "dut.sp"
    instances, ports = {}, []
    for line in source.read_text().splitlines():
        words = line.split()
        if not words or words[0].startswith("*"):
            continue
        name = words[0]
        if name.lower() == ".subckt":
            if ports or words[1] != topology:
                raise ValueError(f"expected a single flat subcircuit in {source}")
            ports = words[2:]
        elif name.startswith("."):
            continue
        elif name.startswith("${prefix}"):
            name = name.removeprefix("${prefix}")
            terminals = dict(zip("dgsb", words[1:5], strict=True))
            count = "m" + words[6].strip("${}") if category == "ota" else 1
            if len(words) > 7:
                count = int(words[7].upper().removeprefix("M="))
            instances[name] = dict(terminals=terminals, model=words[5].strip("${}"),
                                   size=words[6].strip("${}"), multiplicity=count)
        elif name[0] in {*IDEAL, "R", "C"}:
            keys = {"Q": ("collector", "base", "emitter"), "K": ()}.get(name[0], ("+", "-"))
            controls = [n.strip() for pair in re.findall(r"\bv\(([^)]+)\)", line, re.I) for n in pair.split(",")]
            if name[0] in "EG" and not words[3].lower().startswith(("vol=", "cur=")):
                controls.extend(words[3:5])
            instances[name] = dict(terminals=dict(zip(keys, words[1:])), definition=line, control_nets=controls)
        else:
            raise ValueError(f"unsupported template element {name} in {source}")
    if not ports or not instances:
        raise ValueError(f"incomplete template {source}")
    return {"class": category, "ports": ports, "instances": instances}


@lru_cache
def release_cells() -> dict:
    """Design counts per released topology and process, including single-process imports."""
    counts = {}
    tree = topologies()
    for phase in PHASES:
        with (ANAKIM / "data/releases" / phase / "cells.csv").open(newline="") as stream:
            for row in csv.DictReader(stream):
                name, pdk = key = row["topology"], row["pdk"]
                count = sum(int(row[s]) for s in ("train", "validation", "test"))
                if key in counts or count <= 0 or tree.get(name) != row["category"]:
                    raise ValueError(f"invalid release cell {key} in {phase}")
                counts[key] = count
    if missing := tree.keys() - {name for name, _ in counts}:
        raise ValueError(f"missing release cells for {sorted(missing)}")
    return counts


def selected_cells(names, pdks) -> set:
    """Intersect a requested sweep with published process coverage."""
    return {(name, pdk) for name, pdk in release_cells() if name in names and pdk in pdks}


def left_out_reason(topology: str, instance: str) -> str | None:
    """Why an instance is not drawn, or None when it is."""
    leaf = instance.split(".")[-1]
    if leaf[0].isdigit():
        return None
    return IDEAL.get(leaf[0].upper()) or scope().get(topology, {}).get(instance)


def _positive_integer(value, name, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0 or not float(value).is_integer():
        raise ValueError(f"{name}: expected a positive integer {field}, got {value}")
    return int(value)


def _check_windings(topology, parts, name, inst):
    """The released K record expands two ordered L references into four signed endpoints."""
    windings = inst["windings"]
    if (len(windings) != 2 or windings[0] == windings[1] or windings != inst["definition"].split()[1:3]
            or any(w not in parts or not w.startswith("L") for w in windings)):
        raise ValueError(f"{topology}: invalid winding references on {name}")
    expected = {side + sign: parts[w]["terminals"][sign]
                for side, w in zip(("primary", "secondary"), windings) for sign in ("+", "-")}
    if inst["terminals"] != expected:
        raise ValueError(f"{topology}: inconsistent winding polarity on {name}")


def load(topology: str, pdk: str, sizes: dict) -> Circuit:
    data = graph(topology)
    circuit = Circuit(topology, data["class"], pdk, dict(sizes))
    drawn, outside = set(), {net_name(p) for p in data["ports"]} | {"VDD", "VSS"}
    for name, inst in data["instances"].items():
        nets = {pin: net_name(net) for pin, net in inst["terminals"].items()}
        reason = None if "model" in inst else left_out_reason(topology, name)
        if reason:
            if "windings" in inst:
                _check_windings(topology, data["instances"], name, inst)
            circuit.left_out[name] = reason
            outside |= set(nets.values()) | {net_name(n) for n in inst.get("control_nets", [])}
            continue
        drawn |= set(nets.values())
        label = name.replace(".", "_").upper()
        if "model" in inst:
            count = inst.get("multiplicity", 1)
            if isinstance(count, str):
                count = sizes[count]
            circuit.mos.append(Mos(label, inst["model"], nets["d"], nets["g"], nets["s"], nets["b"],
                                   _positive_integer(sizes[inst["size"]], name, "width"),
                                   _positive_integer(count, name, "multiplicity")))
        else:
            words = inst["definition"].split()
            value = evaluate(" ".join(words[3:]), sizes)
            circuit.passives.append(Passive(label, words[0][0].upper(), nets["+"], nets["-"], value))
    circuit.ports = sorted(drawn & outside)
    return circuit


@dataclass
class Design:
    phase: str
    category: str
    topology: str
    pdk: str
    design_id: str | None
    sizes: dict
    corners: dict = field(default_factory=dict)


def released(category: str, topologies: set, pdks: set, design_id=None):
    """Group the release rows by design ID, preserving the source simulation flags."""
    for phase in PHASES:
        path = ANAKIM / "data/releases" / phase / f"{category}.csv.gz"
        if path.exists():
            break
    else:
        raise KeyError(category)
    manifest = json.loads((path.parent / "manifest.json").read_text())
    names = list(manifest["variables"][category])
    records = {}
    with gzip.open(path, "rt", newline="") as stream:
        reader = csv.reader(stream)
        fields = next(reader)
        ti, pi, di, ci, fi = map(fields.index, ("topology", "pdk", "design_id", "corner", "functionality"))
        indices = {k: fields.index(k) for k in names}
        for row in reader:
            key = row[di]
            if row[ti] not in topologies or row[pi] not in pdks or (design_id and key != design_id):
                continue
            sizes = {name: float(row[index]) for name, index in indices.items()}
            if key not in records:
                records[key] = Design(phase, category, row[ti], row[pi], key, sizes)
            design = records[key]
            if (design.topology, design.pdk, design.sizes) != (row[ti], row[pi], sizes):
                raise ValueError(f"inconsistent release rows for {key}")
            if row[ci] in design.corners:
                raise ValueError(f"duplicate corner {row[ci]} for {key}")
            design.corners[row[ci]] = row[fi]
    for design in records.values():
        if design.corners.keys() != {"TT", "FF", "SS"}:
            raise ValueError(f"unexpected corner set for {design.design_id}")
    return records.values()
