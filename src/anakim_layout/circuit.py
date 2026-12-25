"""Read one sized Anakim design and decide which devices are drawn."""

from dataclasses import dataclass, field
from functools import lru_cache
import csv
import gzip
import json
import os
from pathlib import Path
import re

CONFIG = Path(__file__).resolve().parent / "config"
ANAKIM = Path(os.environ.get("ANAKIM_ROOT", Path.cwd().parent / "Anakim-main")).resolve()
PHASES = ("phase1", "phase5")
UNITS = {"meg": 1e6, "g": 1e9, "k": 1e3, "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}
IDEAL = {"E": "behavioral source", "G": "behavioral source", "V": "ideal source", "L": "off-chip inductor",
         "Q": "external bipolar pair"}


@dataclass(frozen=True)
class Mos:
    name: str
    kind: str  # nmos or pmos
    d: str
    g: str
    s: str
    b: str
    width: int  # nm per finger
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


def evaluate(expression: str, values: dict) -> float:
    """Evaluate a template expression such as '0.5meg/gmu' or '2*cpf*1p/damp'."""
    text = expression.strip().strip("'")
    text = re.sub(r"(?<![\w.])(\d+\.?\d*)(meg|g|k|u|n|p|f)\b", lambda m: f"({m[1]}*{UNITS[m[2]]!r})", text)
    if not re.fullmatch(r"[\w\s.+\-*/()]*", text):
        raise ValueError(f"unsupported expression {expression!r}")
    return float(eval(text, {"__builtins__": {}}, dict(values)))  # noqa: S307 - characters checked above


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


def left_out_reason(topology: str, instance: str) -> str | None:
    """Why an instance is not drawn, or None when it is."""
    leaf = instance.split(".")[-1]
    if leaf[0].isdigit():
        return None
    return IDEAL.get(leaf[0].upper()) or scope().get(topology, {}).get(instance)


def load(topology: str, pdk: str, sizes: dict) -> Circuit:
    graph = graphs()[topology]
    circuit = Circuit(topology, graph["class"], pdk, dict(sizes))
    drawn, outside = {"VDD", "VSS"}, {net_name(p) for p in graph["ports"]} | {"VDD", "VSS"}
    for name, inst in graph["instances"].items():
        nets = {pin: net_name(net) for pin, net in inst["terminals"].items()}
        reason = left_out_reason(topology, name)
        if reason:
            circuit.left_out[name] = reason
            outside |= set(nets.values()) | {net_name(n) for n in inst.get("control_nets", [])}
            continue
        drawn |= set(nets.values())
        label = name.replace(".", "_").upper()
        if "model" in inst:
            count = inst.get("multiplicity", 1)
            circuit.mos.append(Mos(label, inst["model"], nets["d"], nets["g"], nets["s"], nets["b"],
                                   int(sizes[inst["size"]]), int(sizes[count] if isinstance(count, str) else count)))
        else:
            text = " ".join(inst["definition"].split()[3:])
            circuit.passives.append(Passive(label, label.split("_")[-1][0], nets["+"], nets["-"], evaluate(text, sizes)))
    circuit.ports = sorted(drawn & outside)
    return circuit


@dataclass
class Design:
    phase: str
    category: str
    topology: str
    pdk: str
    design_id: str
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
            if key not in records:
                sizes = {name: float(row[index]) for name, index in indices.items()}
                records[key] = Design(phase, category, row[ti], row[pi], key, sizes)
            records[key].corners[row[ci]] = row[fi]
    return records.values()
