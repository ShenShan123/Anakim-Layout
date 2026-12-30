"""ICsprout55 interconnect extraction with Calibre CCI and StarRC or Quantus."""

import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import shutil
import time

from anakim_layout import circuit, reference
from anakim_layout.tech import ICS55, ICS55_LAYOUT_SCALE, ICS55_QUANTUS_LAYERS, ICS55_QUANTUS_VIAS, ICS55_REVISION
from . import extraction, pex, rcnet, spice, tools


def _calibre(work, c, cfg, gds, root, query):
    """Generate the CCI database from the same independent per-finger reference."""
    top = c.topology.upper()
    files = spice.ics55_files(root, "pv/")
    for path in files.values():
        if path.suffix == ".lvs":
            text = path.read_text().replace('"TOPCELL"', f'"{top}"').replace("TOPCELL.", "block.")
            text = text.replace("#DEFINE RC_EXTRACT FALSE", "#DEFINE RC_EXTRACT TRUE")
            # The kit requires soft well checks off in CCI mode. The input
            # already passed the package's independent body connectivity test.
            text = text.replace("#DEFINE SOFT_CHECK TRUE", "#DEFINE SOFT_CHECK FALSE")
            (work / "ICsprout_CalLVS.lvs").write_text(text)
        elif path.name in ("subckt.sp", "hcell_list"):
            shutil.copyfile(path, work / path.name)
    cdl = reference.spice(c.topology, c.sizes, c.ports, ICS55.length / 1000)
    for kind, model in cfg["models"].items():
        cdl = cdl.replace(f" {kind.upper()} L=", f" {model} L=")
    (work / "block.cdl").write_text(cdl)
    shutil.copyfile(gds, work / "block.gds")
    calibre = tools.executable("calibre")
    tools.run(work, "lvs.log", [calibre, "-lvs", "-hier", "-hcell", "hcell_list", "-spice",
                                "extracted.sp", "ICsprout_CalLVS.lvs"])
    report = (work / "lvs.rep").read_text()
    if (not re.search(rf"^\s*CORRECT\s+{re.escape(top)}\s+{re.escape(top)}\s*$", report, re.M)
            or "INCORRECT" in report):
        raise ValueError(f"Calibre LVS did not match {top}, inspect {work / 'lvs.rep'}")
    (work / "query_cmd").write_text(query.replace("pcell_name", top))
    log = tools.run(work, "query.log", [calibre, "-query_input", "query_cmd", "-query", "svdb", top])
    if "QUERY SERVER COMPLETED" not in log or re.search(r"^\s*ERROR", log, re.M):
        raise ValueError(f"Calibre query failed, inspect {work / 'query.log'}")


def starrc_driver():
    """QuickCap may put a different StarXtract ahead of the StarRC driver."""
    if "STARXTRACT" not in os.environ and (engine := shutil.which("xTractor")):
        sibling = Path(engine).absolute().with_name("StarXtract")
        if sibling.is_file():
            return sibling
    return tools.executable("StarXtract")


def _starrc(work, c, cfg, gds, root):
    grid, = spice.ics55_files(root, "techfile/nxtgrd/").values()
    cci = root / "pv/CCI"
    _calibre(work, c, cfg, gds, root, (cci / "query_cmd").read_text())
    shutil.copyfile(grid, work / grid.name)
    shutil.copyfile(cci / "ICsprout55_tran.map", work / "ICsprout55_tran.map")
    top = c.topology.upper()
    text = (cci / "CCI_cmd").read_text().replace("pcell_name", top)
    text = text.replace("POWER_EXTRACT: NO", "POWER_EXTRACT: YES")
    text = text.replace("TRANSLATE_RETAIN_BULK_LAYERS: NO", "TRANSLATE_RETAIN_BULK_LAYERS: YES")
    (work / "CCI_cmd").write_text(text)
    log = tools.run(work, "starrc.log", [starrc_driver(), "CCI_cmd"])
    if re.search(r"^ERROR:|Errors:\s*[1-9]|EX-2196|SX-0959", log, re.M) or not re.search(r"^Done\s+Elp=", log, re.M):
        raise ValueError(f"StarRC failed or left dangling vias, inspect {work / 'starrc.log'}")
    return work / f"{top}.spf", grid


_QUANTUS = """\
input_db -type calibre -directory_name ./query_output -run_name Design -layer_map_file ./query_output/Design.gds.map -device_property_value 7 -instance_property_value 6 -net_property_value 5
process_technology -technology_directory ./tech
extract -selection all -type rc_coupled -use_field_solver default_accuracy -field_solver_type probabilistic
extraction_setup -net_name_space SCHEMATIC
capacitance -ground_net VSS
output_db -type dspf -disable_instances false -include_cap_model false -include_res_model false
output_setup -directory_name ./run -file_name result.dspf -net_name_space SCHEMATIC
log_file -file_name quantus.log
"""


def quantus_query(quantus):
    example = quantus.resolve().parents[2] / "share/extraction/examples/query_cmd"
    return Path(os.environ.get("QUANTUS_QUERY", example))


def _quantus(work, c, cfg, gds, root):
    """Build a private field solver technology file from the pinned ICT."""
    quantus = tools.executable("quantus")
    techgen = tools.executable("Techgen")
    query = quantus_query(quantus)
    (work / "query_output").mkdir()
    _calibre(work, c, cfg, gds, root, query.read_text())
    tech = work / "tech"
    tech.mkdir()
    ict, = spice.ics55_files(root, "techfile/ict/").values()
    # The ICT uses silicon dimensions but omits the ITF half-node scale.
    # Apply it only to interconnect. SPICE wrappers scale the drawn devices.
    text = ict.read_text().replace("temp_reference", f"layout_scale {ICS55_LAYOUT_SCALE}\n   temp_reference")
    (tech / ict.name).write_text(text)
    layers = [f"pro_layer={key} ext_layer={value}" for key, value in ICS55_QUANTUS_LAYERS.items()]
    layers += [f"pro_cont={key} ext_cont={value}" for key, value in ICS55_QUANTUS_VIAS.items()]
    (tech / "layers").write_text("\n".join(layers) + "\n")
    tools.run(tech, "field.log", [techgen, "-standalone_fs", ict.name])
    tools.run(tech, "compilation.log", [techgen, "-compilation", "-lvs_query_directory", "../query_output",
                                        "-lvs_run_name", "Design", "-layer_setup", "layers",
                                        "-length_units", "meters", "."])
    (work / "quantus.cmd").write_text(_QUANTUS)
    deadline = time.monotonic() + 1800
    tools.run(work, "quantus.console", [quantus, "-cmd", "quantus.cmd"], timeout=1800)
    netlist = work / "result.dspf"
    _quantus_report(work / "quantus.log", netlist, deadline)
    return netlist, tech / ict.name


def _quantus_report(path, netlist, deadline):
    # Some Quantus launches report normal termination before the field
    # solver finishes. Require both the output stage and its device totals.
    while True:
        log = path.read_text()
        if re.search(r"^\s*ERROR |terminated abnormally", log, re.M):
            raise ValueError(f"Quantus failed, inspect {path}")
        counts = re.search(r"Output statistics:\s+R:\s+(\d+)\s+C:\s+(\d+)", log)
        if counts and "Quantus terminated normally" in log:
            break
        if time.monotonic() >= deadline:
            raise ValueError(f"missing Quantus completion in {path}")
        time.sleep(1)
    data = netlist.read_text()
    if ("DONE OUTPUT stage" not in log or not re.search(r"Shorted Incomplete Nets:\s+0\b", log)
            or any(len(re.findall("^" + k, data, re.M)) != int(v) for k, v in zip("RC", counts.groups()))):
        raise ValueError(f"incomplete Quantus extraction, inspect {path}")


def _value(token):
    scale = {"m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15, "a": 1e-18}
    suffix = token[-1].lower()
    value = float(token[:-1]) * scale[suffix] if suffix in scale else float(token)
    if not math.isfinite(value):
        raise ValueError(f"invalid DSPF number {token}")
    return value


def adapt(text, c, models):
    """Verify the collapsed network, then simulate the original distributed one."""
    lines = re.sub(r"\n\+\s*", " ", text).splitlines()
    rows = [line.partition(" $")[0].split() for line in lines if line.strip() and not line.lstrip().startswith("*")]
    header, *elements, end = rows
    ports = header[2:]
    if (header[:2] != [".SUBCKT", c.topology.upper()] or sorted(ports) != sorted(c.ports)
            or end[0].upper() != ".ENDS" or end[1:] not in ([], [header[1]])):
        raise ValueError("wrong or incomplete DSPF interface")
    kinds = {model: kind for kind, model in models.items()}
    mos, wires, caps, diodes, seen = [], [], [], [], set()
    # Use simple, unique internal names. DSPF separators such as ':' and '#'
    # have different meanings in the two SPICE readers.
    names = {port: port for port in ports}

    def node(key):
        return names.setdefault(key, f"rc_{len(names)}")

    devices = []
    for fields in elements:
        name = fields[0]
        if name.lower() in seen:
            raise ValueError(f"duplicate DSPF element {name}")
        seen.add(name.lower())
        kind = name[0].upper()
        if kind in ("R", "C"):
            _, a, b, raw = fields
            if _value(raw) <= 0:
                raise ValueError(f"nonpositive parasitic {name}")
            (wires if kind == "R" else caps).append((a, b))
            devices.append(f"{kind}{len(devices)} {node(a)} {node(b)} {raw}")
            continue
        if kind in ("X", "M") and len(fields) > 5 and fields[5] in kinds:
            _, d, g, s, b, model, *options = fields
            geom = dict(opt.lower().split("=") for opt in options)
            if (len(geom) != len(options) or not {"l", "w", "nf", "ad", "as", "pd", "ps"} <= geom.keys()
                    or any(_value(v) < 0 for v in geom.values())
                    or any(_value(geom.get(k, "1")) != 1 for k in ("nf", "mr", "multi", "m"))
                    or not math.isclose(_value(geom["l"]) * 1e9, ICS55.length)
                    or _value(geom.get("prelayout", "0")) != 0):
                raise ValueError(f"wrong DSPF multiplicity, length or model mode on {name}")
            width = _value(geom["w"]) * 1e9
            if not math.isclose(width, round(width)):
                raise ValueError(f"off-grid DSPF width on {name}")
            mos.append((kinds[model], round(width), g, b, s, d))
            pins = " ".join(map(node, (d, g, s, b)))
            attrs = " ".join(f"{k}={v}" for k, v in geom.items() if k not in ("multi", "m"))
            devices.append(f"X{len(mos)} {pins} {model} {attrs}")
        elif kind == "D" and len(fields) > 3 and fields[3] == "parasitic_nwd":
            _, a, b, *attrs = fields
            diodes.append((a, b))
            devices.append(f"D{len(diodes)} {node(a)} {node(b)} " + " ".join(attrs))
        else:
            raise ValueError(f"unsupported DSPF element {name}")
    if not wires or not caps:
        raise ValueError("missing DSPF interconnect resistance or capacitance")
    root = rcnet._components(wires, ports)
    mapping = extraction.check_network(c, [(k, w, root(g), root(b), root(s), root(d))
                                           for k, w, g, b, s, d in mos], [], {})
    if any(root(n) not in mapping for n in names):
        raise ValueError("unconnected DSPF node")
    if any(m.kind == "pmos" for m in c.mos) and not diodes:
        raise ValueError("missing extracted well diode")
    if any((root(a), root(b)) != ("VSS", "VDD") for a, b in diodes):
        raise ValueError("unexpected DSPF well diode terminals")
    probes = {name: node(n) for n, name in mapping.items()}
    stats = dict(fingers=len(mos), strips=0, wire_r=len(wires), wire_c=len(caps), well_diodes=len(diodes))
    # The independent wrapper expects a call in exactly the declared order.
    pins = " ".join("0" if pin == "VSS" else pin for pin in ports)
    return "\n".join([".subckt flat " + " ".join(ports), *devices, ".ends", f"Xdut {pins} flat"]), probes, stats


def extract(c, cfg, gds, work, extractor, root):
    if c.pdk != ICS55.name or c.passives or not c.mos:
        raise ValueError("the ICsprout55 CCI adapter requires a MOS-only physical core")
    if cfg["revision"] != ICS55_REVISION or cfg["length_nm"] != ICS55.length:
        raise ValueError("wrong ICsprout55 model revision or length")
    work.mkdir(parents=True)
    if extractor == "starrc":
        netlist, technology = _starrc(work, c, cfg, gds, root)
    elif extractor == "quantus":
        netlist, technology = _quantus(work, c, cfg, gds, root)
    else:
        raise ValueError(f"unknown extractor {extractor}")
    text = netlist.read_text()
    if extractor == "starrc" and f"HALF_NODE_SCALING_FACTOR {ICS55_LAYOUT_SCALE}" not in text:
        raise ValueError("missing StarRC half-node scaling factor")
    core, probes, stats = adapt(text, c, cfg["models"])
    stats.update(rc_technology_sha256=sha256(technology.read_bytes()).hexdigest(),
                 dspf_sha256=sha256(netlist.read_bytes()).hexdigest(), rc_corner="TYP", layout_scale=ICS55_LAYOUT_SCALE)
    report = dict(extractor=extractor, topology=c.topology, gds_sha256=sha256(gds.read_bytes()).hexdigest(),
                  netlist=netlist.name, **stats)
    (work / "extraction.json").write_text(json.dumps(report, indent=2) + "\n")
    return core, probes, stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--block", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="new directory for DSPF, logs and reports")
    parser.add_argument("--extractor", choices=("starrc", "quantus"), required=True)
    parser.add_argument("--icsprout55", type=Path, default=os.environ.get("ICS55_ROOT"))
    args = parser.parse_args()
    if not args.icsprout55:
        parser.error("set ICS55_ROOT or supply --icsprout55")
    try:
        record, c, gds = pex.verified_layout(args.block)
        if record["model_revision"] != ICS55_REVISION:
            parser.error("expected a verified ICsprout55 v2 layout")
        cfg = json.loads((circuit.ANAKIM / "configs/pdks/icsprout55.json").read_text())
        extract(c, cfg, gds, args.out, args.extractor, args.icsprout55.resolve())
        print((args.out / "extraction.json").read_text(), end="")
    except (ValueError, OSError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
