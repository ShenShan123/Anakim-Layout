"""Extract interconnect parasitics from verified GDS with Magic."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
import os
import re
from pathlib import Path
import subprocess

import gdstk
import numpy as np

from anakim_layout import circuit, reference
from anakim_layout.tech import TECHS

MAGIC_VARIANTS = {"sky130": "sky130A", "gf180mcu": "gf180mcuC"}


# Read an already flattened GDS. A bank's n-well and its PMOS devices live
# in different GDS cells and need to be interpreted together during import.
_SCRIPT = """\
drc off
gds rescale true
gds read $::env(GDS)
load $::env(TOP)
select top cell
flatten flat
load flat
select top cell
foreach pin $::env(PORTS) {
    if {![port $pin exists]} {
        findlabel $pin
        port make
        if {!$::env(FULL)} {
            port class input
            port use signal
        }
    }
}
select top cell
extract all
feedback save feedback.txt
puts "FEEDBACK [feedback count]"
ext2sim labels on
ext2sim
extresist threshold 0
extresist mindelay 0
extresist minres 0
extresist simplify off
if {!$::env(FULL)} {
    foreach pin $::env(PORTS) { extresist include $pin }
}
foreach pin $::env(LUMPED) { extresist ignore $pin }
extresist all
ext2spice lvs
ext2spice cthresh 0
ext2spice extresist on
ext2spice -o rc.spice
quit -noprompt
"""


def _capacitances(ext, inputs):
    """Sum substrate and incident coupling terms once, with all other nets fixed."""
    ground, coupled = {}, defaultdict(float)
    scale = None
    for line in ext.splitlines():
        fields = line.replace('"', '').split()
        if not fields:
            continue
        if fields[0] == "scale":
            scale = float(fields[2]) / 1000  # aF to fF
        elif fields[0] == "node" and fields[1] in inputs:
            ground[fields[1]] = float(fields[3])
        elif fields[0] == "cap":
            for pin in fields[1:3]:
                if pin in inputs:
                    coupled[pin] += float(fields[3])
    if not scale or ground.keys() != set(inputs):
        raise ValueError("missing input capacitance or scale in Magic extraction")
    return {pin: (ground[pin] + coupled[pin]) * scale for pin in inputs}


def _gate_resistances(pin, network, gates, fingers):
    """Ground the port and inject 1 A at each gate separately, including parallel paths."""
    nodes = {pin: 0}
    pending = [pin]
    while pending:
        for other in network[pending.pop()]:
            if other not in nodes:
                nodes[other] = len(nodes)
                pending.append(other)
    terminals = [nodes[g] for g in gates if g in nodes]
    if not terminals or len(terminals) != fingers or not all(terminals):
        raise ValueError(f"{pin} expected {fingers} gate paths, got {len(terminals)}")
    laplacian = np.zeros((len(nodes), len(nodes)))
    for node, i in nodes.items():
        for other, conductance in network[node].items():
            laplacian[i, i] += conductance
            laplacian[i, nodes[other]] -= conductance
    effective = np.linalg.inv(laplacian[1:, 1:]).diagonal()
    return sorted(float(effective[i - 1]) for i in terminals)


def read_metrics(ext, spice, inputs, total_fingers):
    """Validate the extracted MOS count and every gate path before reporting either input."""
    caps = _capacitances(ext, inputs)
    network = defaultdict(lambda: defaultdict(float))
    gates = []
    for line in spice.splitlines():
        fields = line.split()
        if line.startswith("R"):
            _, a, b, value = fields
            if not math.isfinite(float(value)) or float(value) <= 0:
                raise ValueError(f"invalid extracted resistance {value}")
            conductance = 1 / float(value)
            network[a][b] += conductance
            network[b][a] += conductance
        elif line.startswith(("X", "M")) and len(fields) > 5 and "fet" in fields[5]:
            gates.append(fields[2])
    if len(gates) != total_fingers:
        raise ValueError(f"Magic extracted {len(gates)} of {total_fingers} MOS fingers")
    metrics = {}
    for pin, count in inputs.items():
        paths = _gate_resistances(pin, network, gates, count)
        if any(not math.isfinite(v) or v <= 0 for v in [caps[pin], *paths]):
            raise ValueError(f"invalid parasitics for {pin}")
        metrics[pin] = dict(cap_ff=caps[pin], mean_r_ohm=sum(paths) / count, gate_r_ohm=paths)
    return metrics


def _tied_terminals(feedback, ext, c):
    """Accept only boxes on MOS fingers whose diffusions intentionally share a named pin."""
    expected = Counter((m.kind, m.width, m.s) for m in c.mos if m.d == m.s and m.s in c.ports
                       for _ in range(m.fingers))
    devices = {}
    for line in ext.splitlines():
        if line.startswith("device msubckt "):
            fields = line.replace('"', '').split()
            if len(fields) == 19 and fields[13] == fields[16] and fields[14] == "0":
                devices[tuple(fields[3:5])] = fields
    if not feedback.strip().startswith("box "):
        return False
    actual = Counter()
    for item in feedback.strip().split("box ")[1:]:
        match = re.fullmatch(r'(-?\d+) (-?\d+) (-?\d+) (-?\d+)\s+feedback add "device missing 1 terminal;'
                             r'\s+connecting remainder to node (\w+)" pale', item.strip())
        if not match:
            return False
        x, y, right, top, rail = match.groups()
        fields = devices.get((x, y))
        if not fields or fields[13] != rail:
            return False
        length, width = int(right) - int(x), int(top) - int(y)
        if fields[7:9] != [f"l={length}", f"w={width}"]:
            return False
        kind = "nmos" if "nfet" in fields[2] else "pmos"
        length_nm = TECHS[c.pdk].length
        if length <= 0 or length_nm % length:
            return False
        actual[kind, width * (length_nm // length), rail] += 1
    return bool(actual) and actual == expected


def run_magic(flat_gds, top, tech_file, work, ports, *, magic="magic", full=False, circuit_check=None, lumped=()):
    """Request all nets for simulation, or limit resistance extraction to the given ports."""
    if "/" in str(magic):
        magic = Path(magic).resolve()
    work.mkdir(parents=True)
    script = work / "extract.tcl"
    script.write_text(_SCRIPT)
    log = work / "magic.log"
    with log.open("w") as stream:
        result = subprocess.run([magic, "-dnull", "-noconsole", "-T", tech_file.resolve(), script.name],
                                cwd=work, stdout=stream, stderr=subprocess.STDOUT, timeout=600,
                                env=dict(os.environ, GDS=str(flat_gds.resolve()), TOP=top,
                                         PORTS=" ".join(ports), FULL=str(int(full)), LUMPED=" ".join(lumped)))
    lines = log.read_text().splitlines()
    if result.returncode or "exttospice finished." not in lines:
        raise RuntimeError(f"incomplete or flagged Magic extraction, inspect {log}")
    ext = (work / "flat.ext").read_text()
    if "FEEDBACK 0" not in lines:
        feedback = (work / "feedback.txt").read_text()
        if (not full or circuit_check is None or f"FEEDBACK {feedback.count('box ')}" not in lines
                or not _tied_terminals(feedback, ext, circuit_check)):
            raise RuntimeError(f"flagged Magic extraction, inspect {log}")
    if f"tech {tech_file.stem}" not in ext.splitlines():
        raise ValueError(f"wrong Magic technology in {work}")
    return ext, (work / "rc.spice").read_text()


def extract(flat_gds: Path, top: str, tech_file: Path, work: Path, inputs: dict, total_fingers: int,
            *, magic="magic"):
    """Run on a KLayout-verified flat GDS with the matching open_pdks Magic technology file."""
    ext, spice = run_magic(flat_gds, top, tech_file, work, inputs, magic=magic)
    metrics = read_metrics(ext, spice, inputs, total_fingers)
    (work / "inputs.json").write_text(json.dumps(metrics, indent=2) + "\n")
    return metrics


def verified_layout(block):
    """Check the saved layout and interface before handing it to another tool."""
    record = json.loads((block / "result.json").read_text())
    gds = block / record["gds"]
    if not (record["passed"] is True and record["drc"]["clean"] is True and record["lvs"]["clean"] is True
            and not record["drc"].get("error") and not record["lvs"].get("error")
            and not record["drc"].get("violations") and not record["lvs"].get("reasons")
            and sha256(gds.read_bytes()).hexdigest() == record["gds_sha256"]):
        raise ValueError("a verified block with the original GDS checksum is required")
    c = circuit.load(record["topology"], record["pdk"], record["sizes"])
    if set(record["ports_nm"]) != set(c.ports):
        raise ValueError("layout ports differ from circuit")
    source = circuit.ANAKIM / "circuits" / c.category / c.topology / "dut.sp"
    if sha256(source.read_bytes()).hexdigest() != record["source_sha256"]:
        raise ValueError(f"source changed since layout generation for {c.topology}")
    reference.check_instances(c)
    return record, c, gds


def verified_block(block, tech_file):
    record, c, gds = verified_layout(block)
    if c.pdk not in MAGIC_VARIANTS:
        raise ValueError(f"Magic extraction is unavailable for {c.pdk}")
    variant = MAGIC_VARIANTS[c.pdk]
    if tech_file.stem != variant or not tech_file.is_file():
        raise ValueError(f"expected the {variant}.tech file for {c.pdk}")
    return record, c, gds


def flatten(gds, out):
    out.mkdir(parents=True)
    top, = gdstk.read_gds(str(gds)).top_level()
    flat = out / "flat.gds"
    gdstk.Library(unit=1e-6, precision=1e-9).add(top.flatten()).write_gds(str(flat))
    return flat, top.name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--block", type=Path, required=True, help="verified layout directory with result.json")
    parser.add_argument("--tech", type=Path, required=True, help="open_pdks Magic technology file")
    parser.add_argument("--out", type=Path, required=True, help="new extraction directory")
    parser.add_argument("--inputs", nargs=2, default=["IP", "IM"], help="two input gate ports")
    parser.add_argument("--magic", default="magic", help="Magic executable")
    args = parser.parse_args()
    try:
        _, c, gds = verified_block(args.block, args.tech)
    except ValueError as error:
        parser.error(str(error))
    inputs = {n: sum(m.fingers for m in c.mos if m.g == n) for n in args.inputs}
    if len(inputs) != 2 or not all(inputs.values()) or not set(inputs) <= set(c.ports):
        parser.error("expected two distinct gate ports")
    flat, top = flatten(gds, args.out)
    metrics = extract(flat, top, args.tech, args.out / "pex", inputs, sum(m.fingers for m in c.mos),
                      magic=args.magic)
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
