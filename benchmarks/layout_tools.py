"""Rebuild the constrained routes, supply cuts and alternating input rows at fixed sizes."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import asdict
import json
from pathlib import Path

from anakim_layout import actions, build, circuit, placement, plans
from anakim_layout.agents import electrical
from anakim_layout.tech import TECHS
from anakim_layout.verification import extraction, ota, pex, postlayout, spice
from benchmarks.compare_align import input_geometry

ROOT = Path(__file__).resolve().parents[1]
BANDGAP = "emitter_ballast"
FLASH = "sys_flash_edge_128"
BLOCKS = {
    "sky130": {"met2": [[500, 37310, 550, 37410]], "via2": [[1200, 35700, 1350, 35800]],
               "met3": [[3175, 36400, 3375, 36700]],
               "maze": [[0, 36970, 3375, 37120], [3175, 36240, 4745, 36390]],
               "stage": [[1240, 16840, 1440, 17040]]},
    "gf180mcu": {"met2": [[2900, 37220, 3010, 37280]], "via2": [[1090, 37210, 1160, 37300]],
                 "met3": [[1025, 36450, 1225, 36750]],
                 "maze": [[0, 37760, 5860, 37980], [5610, 38800, 6875, 38900]],
                 "stage": [[1740, 15800, 1940, 16000]]},
}


def cases():
    with (ROOT / "docs/release/index.csv").open() as stream:
        release = {(r["pdk"], r["topology"]): r for r in csv.DictReader(stream)}
    with (ROOT / "docs/analog/layouts.csv").open() as stream:
        hashes = {r["pdk"]: r["short_gds_sha256"] for r in csv.DictReader(stream) if r["topology"] == BANDGAP}
    for pdk, widths in (("sky130", (3000, 1400, 2300)), ("gf180mcu", (3400, 1600, 2600))):
        for name in (BANDGAP, FLASH):
            row = release[pdk, name]
            design, = build.select(row["category"], {name}, {pdk}, row["design_id"])
            variants = (["straight", "exit", "met2", "met3", "via2", "maze", "supply"]
                        if name == BANDGAP else ["straight", "stage"])
            for variant in variants:
                yield design, variant, hashes[pdk] if name == BANDGAP else row["gds_sha256"]
        w, m, t = widths
        sizes = dict(inp=w, mir=m, tail=t, minp=4, mmir=1, mtail=1, vb=.55)
        for name in ("ota_5t", "source_degenerated"):
            for variant in ("straight", "alternating"):
                yield circuit.Design("phase1", "ota", name, pdk, None, sizes), variant, None


def options(pdk, variant):
    if variant == "exit":
        return dict(ports_nm={"OUT": [165, 35595] if pdk == "sky130" else [190, 37090]})
    if variant == "supply":
        return dict(supply_vias=True)
    layer = "met3" if variant in ("maze", "stage") else variant
    config = dict(keepouts=[dict(layer=layer, rect_nm=r) for r in BLOCKS[pdk][variant]])
    if variant == "stage":
        config["stage"] = "1"
    return config


def _layout(out, design, variant, expected):
    pdk, name = design.pdk, design.topology
    c = circuit.load(name, pdk, design.sizes)
    tech = TECHS[pdk]
    short = name == BANDGAP
    base = placement.select_plan(c, tech, short_wires=short)
    spec = plans.recipe(c, base)
    if variant == "alternating":
        spec = plans.alternating_recipe(c, tech, base)
    elif variant != "straight":
        spec["route_options"] = options(pdk, variant)
    result = build.build(design, out, recipe=spec, short_wires=short)
    block = (out / result["report"]).parent
    report = json.loads((block / "result.json").read_text())
    if not result["passed"] or not result["drc_clean"] or not result["lvs_clean"] or result["drc_violations"] != 0:
        raise ValueError(f"physical failure in {block}")
    if variant == "straight" and expected and result["gds_sha256"] != expected:
        raise ValueError(f"changed archived baseline in {block}")
    record = plans.read(block / "plan.json")
    actions.check_requirements(c, tech, spec, report)
    replay = build._generate(design, out / "replay", True, short, replay=record)
    if replay.gds.read_bytes() != (block / report["gds"]).read_bytes() or replay.record["plan_sha256"] != report["plan_sha256"]:
        raise ValueError(f"nonidentical replay in {block}")
    detail = record["routing"].get("detail", {})
    if "route_options" in spec:
        expected_ports = plans._routing(base.channel)["ports_nm"]
        if variant == "exit":
            expected_ports["OUT"][1] -= 150
        if record["routing"]["ports_nm"] != expected_ports:
            raise ValueError("moved a fixed exit")
        if variant == "maze" and "A*" not in detail["OUT"]["methods"]:
            raise ValueError("expected a bounded search")
        if variant == "stage" and set(detail) != {"HIGH1"}:
            raise ValueError("unexpected stage edit")
    return block, dict(pdk=pdk, topology=name, variant=variant, design_id=design.design_id,
                       gds_sha256=result["gds_sha256"], area_um2=result["area_um2"], wire_nm=report["routing_length_nm"],
                       fingers=result["fingers"], changed_nets=" ".join(sorted(detail)),
                       extra_vias=sum(len(d.get("pads_nm", [])) for d in detail.values()),
                       drc_rules=result["drc_rules"], drc_violations=result["drc_violations"], lvs=result["lvs_clean"])


def _resistance(netlist, c, pin, keys):
    """Effective resistance from one port to each matching MOS terminal."""
    network = defaultdict(lambda: defaultdict(float))
    terminals = []
    for line in netlist.splitlines():
        parts = line.split()
        if line.startswith("R") and not line.startswith("Rstrip"):
            _, a, b, r = parts
            network[a][b] += 1/float(r)
            network[b][a] += 1/float(r)
        elif line.startswith("X") and not line.startswith("Xdut"):
            terminals.extend(parts[" dgsb".index(key)] for key in keys)
    count = sum(m.fingers for m in c.mos for key in keys if getattr(m, key) == pin)
    values = pex._gate_resistances(pin, network, terminals, count)
    return sum(values)/len(values)


def _grid(block, prepared, args, rc):
    import klayout.db as db
    c, pre, post, _, stats = prepared
    work = args.out / c.pdk / c.topology
    lib = db.Layout()
    lib.read(str(work / "flat.gds"))
    top = lib.top_cell()
    tech, gates = TECHS[c.pdk], {}
    geo = input_geometry(lib, top, top.bbox(), tech, channels=gates)
    if geo["centroid_distance_um"] != 0 or geo["ip_edge_um"] or geo["im_edge_um"]:
        raise ValueError(f"lost matching or edge access in {block}")
    # Establish the row order from label-to-gate continuity on the masks.
    order = defaultdict(list)
    for pin, boxes in gates.items():
        for box in boxes:
            if box.width() != tech.length or box.height() != c.sizes["inp"]:
                raise ValueError("wrong gate dimensions")
            order[box.center().y].append((box.center().x, "A" if pin == "IP" else "B"))
    pattern = "/".join("".join(k for _, k in sorted(order[y])) for y in sorted(order))
    if pattern != ("ABBA/BAAB" if rc["variant"] == "alternating" else "AABBBBAA"):
        raise ValueError(f"wrong physical input order {pattern}")
    mapping = {}
    mos, _, _ = extraction.checked_network(tech, work / "flat.gds", c, net_map=mapping)
    sources = []
    for device in [m for m in c.mos if m.g in ("IP", "IM")]:
        paths = [{mapping[s], mapping[d]} for _, _, g, _, s, d in mos if g == device.g]
        if len(paths) != device.fingers or any(p != {device.s, device.d} for p in paths):
            raise ValueError("wrong input branches or shorted sources")
        sources.append(device.s)
    rc.update(centroid_distance_um=geo["centroid_distance_um"], gate_order=pattern, sources=" ".join(sources))
    for pin in ("IP", "IM"):
        rc[pin.lower()+"_r_ohm"] = _resistance(post, c, pin, "g")
    rows = []
    for corner, temp in (("TT", 25), ("SS", 125), ("FF", -40)):
        _, cards = spice.model_cards(c.pdk, corner, stats["model_revision"])
        vdd = 1.8 if c.pdk == "sky130" else 3.3
        row = dict(corner=corner, vdd_v=vdd, temperature_c=temp)
        for side, dut in (("pre", pre), ("post", post)):
            path = work / corner / side
            metrics = ota.simulate(path, c, cards, dut, vdd, temp, args.ngspice)
            if metrics != ota.measurements(path, vdd):
                raise ValueError("inconsistent raw OTA evidence")
            row.update({side+"_"+k: v for k, v in metrics.items()})
        rows.append(row)
    return rows


def compare(task):
    out, (design, variant, expected) = task
    out = out / variant
    block, result = _layout(out, design, variant, expected)
    if design.topology == FLASH:
        print(design.pdk, design.topology, variant, "physical replay passed", flush=True)
        return [result]
    tech, args = electrical.environment(design.pdk, out / "simulation", postlayout.CORNERS)
    if args.simulator != "ngspice":
        raise ValueError("use ngspice for this comparison")
    prepared = postlayout.prepare(block, tech, args)
    c, _, post, _, stats = prepared
    if stats.get("lumped_nets") or not stats["wire_r"] or not stats["wire_c"]:
        raise ValueError("distributed RC required")
    result.update({k: stats[k] for k in ("wire_r", "wire_c", "distributed_nets", "magic_nets")})
    directory = args.out / c.pdk / c.topology / "pex"
    ext = (directory / "flat.ext").read_text()
    caps = pex._capacitances(ext, ["VDD", "OUT"] if c.topology == BANDGAP else ["IP", "IM"])
    result.update({k.lower()+"_ff": v for k, v in caps.items()})
    if c.topology == BANDGAP:
        result["vdd_r_ohm"] = _resistance(post, c, "VDD", "ds")
        conditions = electrical._rows(asdict(design), args.corners)
        rows = [postlayout.run_corner(prepared, conditions[corner], args) for corner in args.corners]
        if not all(row["reproduced"] for row in rows):
            raise ValueError(f"schematic mismatch in {block}")
    else:
        rows = _grid(block, prepared, args, result)
    print(c.pdk, c.topology, variant, [r["post_functionality"] for r in rows], flush=True)
    keys = ("corner", "temperature_c", "vdd_v", "condition_id")
    metrics = ("functionality", "ref_v", "supply_power_w", "gm_s", "bw_hz", "pulse_swing_v")
    fields = keys + tuple(side+"_"+key for side in ("pre", "post") for key in metrics)
    return [result | {k: row[k] for k in fields if k in row} for row in rows]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    with ProcessPoolExecutor(args.jobs) as pool:
        results = pool.map(compare, ((args.out, task) for task in cases()))
        rows = [row for group in results for row in group]
    with (args.out / "measurements.csv").open("w", newline="") as stream:
        columns = dict.fromkeys(k for row in rows for k in row)
        writer = csv.DictWriter(stream, columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
