"""Run ALIGN in its own environment, retaining both tools' inputs and KLayout evidence."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from anakim_layout import circuit, layout, reference
from anakim_layout.tech import SKY130
from anakim_layout.verification import klayout, parameters


OTAS = ("ota_5t", "diode_load", "symmetric_mirror", "folded_cascode", "telescopic")
RELEASED = (*OTAS, "cmos_driver", "ag_quench", "linear_deg_41", "shunt_series_63",
            "string_tree_7b", "flash_preamp_6b")


def align_spice(c, length_nm):
    """ALIGN's SKY130 generator uses W per finger and NF * M fingers."""
    lines = [f".subckt {c.topology} {' '.join(c.ports)}"]
    for m in c.mos:
        model = "sky130_fd_pr__" + m.kind[0] + "fet_01v8"
        lines.append(f"M{m.name} {m.d} {m.g} {m.s} {m.b} {model} "
                     f"l={length_nm}e-9 w={m.width}e-9 nf={m.fingers} m=1")
    lines += [f"{p.kind}{p.name} {p.a} {p.b} {p.value:.12g}" for p in c.passives]
    return "\n".join([*lines, f".ends {c.topology}", ""])


def cases(library, released=RELEASED):
    for name in released:
        path = library / "sky130" / circuit.topologies()[name] / name
        record = json.loads((path / "result.json").read_text())
        if not record["passed"] or record["topology"] != name or record["pdk"] != "sky130":
            raise ValueError(f"Invalid source record at {path}")
        yield "release", name, record["design_id"], record["sizes"], SKY130
    for nf in (2, 4):
        for name in OTAS:
            sizes = dict(inp=840, mir=1260, tail=1680, minp=nf, mmir=nf, mtail=nf)
            # Keep the 330 nm LI straps 170 nm apart on the shorter gate pitch.
            tech = replace(SKY130, length=150, mos=replace(SKY130.mos, poly_gap=90))
            yield f"nf{nf}", name, None, sizes, tech


def prepare(case, out, *, common_centroid=True):
    cohort, name, design_id, sizes, tech = case
    c = circuit.load(name, tech.name, sizes)
    reference.check_instances(c)
    root = out / cohort / name
    netlist = root / "input" / name
    netlist.mkdir(parents=True)
    (netlist / f"{name}.sp").write_text(align_spice(c, tech.length))
    supplies = [dict(constraint=constraint, ports=[net]) for net, constraint in
                (("VDD", "PowerPorts"), ("VSS", "GroundPorts")) if net in c.ports]
    (netlist / f"{name}.const.json").write_text(json.dumps(supplies, indent=2))
    work = root / "anakim"
    work.mkdir()
    gds = work / f"{name}.gds"
    geom = layout.write_gds(c, tech, gds, common_centroid=common_centroid)
    parameters.check_readback(c, tech, gds, geom)
    (work / "geometry.json").write_text(json.dumps(geom, indent=2))
    (work / "reference.cir").write_text(reference.spice(name, sizes, c.ports, tech.length / 1000))
    return root


def run_align(root, executable, pdk):
    work = root / "align"
    work.mkdir()
    command = [executable, root / "input" / root.name, "-p", pdk, "-n", "4", "--seed", "0"]
    with (work / "run.log").open("w") as log:
        try:
            result = subprocess.run(command, cwd=work, stdout=log, stderr=subprocess.STDOUT, timeout=300,
                                    env=dict(os.environ, PYTHONHASHSEED="0", OMP_NUM_THREADS="1",
                                             OPENBLAS_NUM_THREADS="1"))
            code = result.returncode
        except subprocess.TimeoutExpired:
            code = "timeout"
    (work / "status.txt").write_text(str(code))
    print(root.parent.name, root.name, code, [g.name for g in work.glob("*.gds")], flush=True)


def input_geometry(library, top, bounds, tech=SKY130, *, channels=None):
    """Find the two gate nets through their labels, then measure only their connected masks."""
    import klayout.db as db

    nets = db.LayoutToNetlist(db.RecursiveShapeIterator(library, top, []))

    def mask(name):
        return nets.make_polygon_layer(library.layer(*tech.layers[name]), name)

    poly, diff = mask("poly"), mask("diff")
    if tech.fin_pitch:
        poly = poly - mask("gcut")
    metals = [mask(f"met{i}") for i in range(1, 6)]
    cuts = [mask("contact")]
    chain = [poly, mask("lig")] if tech.fin_pitch else [poly]
    chain.extend([cuts[0], metals[0]])
    for i, metal in enumerate(metals):
        layer, _ = tech.layers[f"met{i + 1}"]
        nets.connect(metal, nets.make_text_layer(library.layer(layer, tech.layers["label"][1]), f"L{i}"))
        if i:
            cuts.append(mask(f"via{i}"))
            chain.extend([cuts[-1], metal])
    for layer in chain:
        nets.connect(layer)
    for a, b in zip(chain, chain[1:]):
        nets.connect(a, b)
    nets.extract_netlist()
    gates, areas, cut_counts, edge = {}, {}, {}, {}
    for net in next(nets.netlist().each_circuit()).each_net():
        if net.name not in ("IP", "IM"):
            continue
        if net.name in gates:
            return {}
        gate = (nets.shapes_of_net(net, poly, True) & diff).merged()
        if gate.is_empty():
            return {}
        gates[net.name] = gate
        shapes = [nets.shapes_of_net(net, m, True).merged() for m in metals]
        areas[net.name] = sum(layer.area() for layer in shapes)
        bbox = db.Box()
        for layer in shapes:
            bbox += layer.bbox()
        edge[net.name] = min(bbox.left - bounds.left, bounds.right - bbox.right,
                             bbox.bottom - bounds.bottom, bounds.top - bbox.top)
        cut_counts[net.name] = sum(nets.shapes_of_net(net, v, True).count() for v in cuts)
    if gates.keys() != {"IP", "IM"}:
        return {}

    def centroid(region):
        # All input gates must be rectangular for this measurement.
        assert all(p.is_box() for p in region.each())
        return tuple(sum(p.area() * getattr(p.bbox().center(), axis) for p in region.each()) / region.area()
                     for axis in ("x", "y"))

    a, b = gates["IP"], gates["IM"]
    if channels is not None:
        for name, region in gates.items():
            channels[name] = [p.bbox() for p in region.each()]
    dx = a.bbox().left + b.bbox().right
    reflected = a.transformed(db.Trans(db.Trans.M90, dx, 0))
    (ax, ay), (bx, by) = centroid(a), centroid(b)
    mismatch = 200 * abs(areas["IP"] - areas["IM"]) / sum(areas.values())
    return dict(mirror_x=(reflected ^ b).is_empty(),
                centroid_distance_um=round(((ax - bx)**2 + (ay - by)**2)**0.5 * library.dbu, 6),
                ip_metal_um2=round(areas["IP"] * library.dbu**2, 6),
                im_metal_um2=round(areas["IM"] * library.dbu**2, 6),
                metal_mismatch_pct=round(mismatch, 3), ip_cuts=cut_counts["IP"], im_cuts=cut_counts["IM"],
                ip_edge_um=round(edge["IP"] * library.dbu, 6), im_edge_um=round(edge["IM"] * library.dbu, 6))


def measure(gds, c, tech, ref, work, paired):
    import klayout.db as db

    work.mkdir(parents=True)
    lib = db.Layout()
    lib.read(str(gds))
    top = lib.top_cell()
    top.flatten(True)
    # Flat, common top name for physical finger counting and LVS net binding.
    top.name = c.topology.upper()
    flat = work / "flat.gds"
    lib.write(str(flat))
    masks = db.Box()
    used = set(tech.layers.values()) - {tech.layers["label"]}
    for index in lib.layer_indexes():
        layer = lib.get_info(index)
        if (layer.layer, layer.datatype) in used:
            masks += top.bbox_per_layer(index)
    assert not masks.empty()
    w, h = (round(v * lib.dbu * 1000) for v in (masks.width(), masks.height()))
    drc = klayout.drc(tech, gds, work)
    lvs = klayout.lvs(tech, flat, ref, klayout.finger_groups(c, tech), c.ports, work)
    (work / "checks.json").write_text(json.dumps(dict(drc=drc, lvs=lvs), indent=2))
    if drc["error"] or lvs["error"]:
        raise RuntimeError(f"missing verification evidence for {gds}, see {work}")
    geometry = input_geometry(lib, top, masks, tech) if paired else {}
    if paired and lvs["clean"] and not geometry:
        raise ValueError(f"Could not identify IP and IM on {gds}")
    return dict(width_nm=w, height_nm=h, mask_um2=w*h/1e6,
                bbox_um2=round(top.bbox().area()*lib.dbu**2, 6), markers=sum(drc["violations"].values()),
                drc=drc["clean"], lvs=lvs["clean"], rules=json.dumps(drc["violations"], sort_keys=True),
                **geometry)


def label_deck(out):
    """Use the existing LVS checks and recognize port text on every routed metal."""
    text = klayout.LVS_DECK.read_text()
    old = 'connect(met2, labels(*layers.fetch("label")))'
    assert text.count(old) == 1
    connections = [f'connect(met{i}, labels({SKY130.layers[f"met{i}"][0]}, 5))' for i in range(1, 6)]
    path = out / "multilayer_labels.lvs"
    path.write_text(text.replace(old, "\n".join(connections)))
    return path.resolve()


def compare(case, root):
    cohort, name, design_id, sizes, tech = case
    c = circuit.load(name, tech.name, sizes)
    ref = (root / "anakim/reference.cir").read_text()
    rows = []
    for tool, filename in (("anakim", f"{name}.gds"), ("align", f"{name.upper()}_0.gds")):
        directory = root / tool
        gds = directory / filename
        row = dict(cohort=cohort, topology=name, design_id=design_id, tool=tool,
                   mos=len(c.mos), fingers=sum(m.fingers for m in c.mos), length_nm=tech.length)
        if gds.is_file():
            row.update(status="generated", **measure(gds, c, tech, ref, directory / "verification", cohort != "release"))
        elif tool == "align":
            log = (directory / "run.log").read_text(errors="replace")
            code = (directory / "status.txt").read_text()
            if "should be multiple of fin pitch" in log:
                row.update(status="width_grid")
            elif code == "timeout":
                row.update(status="timeout")
            else:
                raise RuntimeError(f"unexpected ALIGN result for {name}, inspect {directory}")
        else:
            raise FileNotFoundError(gds)
        rows.append(row)
    return rows


def report(out, rows):
    fields = dict.fromkeys(k for row in rows for k in row)
    with (out / "comparison.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True, help="verified --all run")
    parser.add_argument("--align", type=Path, required=True, help="ALIGN schematic2layout.py executable")
    parser.add_argument("--pdk", type=Path, required=True, help="ALIGN SKY130_PDK directory")
    parser.add_argument("--out", type=Path, required=True, help="new comparison directory")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--mirror-only", action="store_true", help="reproduce the original mirrored benchmark")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True)
    jobs = list(cases(args.library))

    def run(case):
        root = prepare(case, out, common_centroid=not args.mirror_only)
        run_align(root, args.align.resolve(), args.pdk.resolve())
        return compare(case, root)

    with patch.object(klayout, "LVS_DECK", label_deck(out)), ThreadPoolExecutor(args.jobs) as pool:
        rows = [row for group in pool.map(run, jobs) for row in group]
    report(out, rows)


if __name__ == "__main__":
    main()
