"""Select release designs, build complete blocks, and record the verification evidence."""

from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path

from anakim_layout import circuit, layout, placement, plans, reference
from anakim_layout.verification import batch, klayout as verify, parameters
from anakim_layout.circuit import ANAKIM, Design
from anakim_layout.tech import ICS55, ICS55_REVISION, TECHS


def _rank(row: Design):
    """Prefer more functional corners, MIM-capable sizes and smaller converter arrays."""
    v = row.sizes
    mim = TECHS[row.pdk].mim
    minimum_ff = mim["minimum"] * 1e15 if mim else 0
    small = sum(v[k] < minimum_ff for k in ("cff", "outff") if k in v)
    if "cpf" in v and v["cpf"] * 1000 < minimum_ff:
        small += 1
    return (-sum(x == "functional" for x in row.corners.values()), small,
            v.get("flypf", 0) + v.get("outpf", 0), row.design_id)


def optimized_designs():
    """Released sizes characterized with the short-wire placement pass."""
    selections = json.loads((circuit.CONFIG / "optimized.json").read_text())
    return {(name, pdk): key for pdk, group in selections.items() for name, key in group.items()}


def select(category, names, pdks, design_id=None, *, preferred=None) -> list[Design]:
    """Read each class table once and select a deterministic sizing per topology and process."""
    expected = circuit.selected_cells(names, pdks)
    if not expected:
        raise ValueError(f"no released sizing for {sorted(names)} on {sorted(pdks)}")
    best, counts = {}, Counter()
    for row in circuit.released(category, names, pdks, design_id):
        key = row.topology, row.pdk
        counts[key] += 1
        if not design_id and preferred and key in preferred and row.design_id != preferred[key]:
            continue
        if key not in best or _rank(row) < _rank(best[key]):
            best[key] = row
    if expected != best.keys():
        raise ValueError(f"no matching design for {sorted(expected - best.keys())}")
    if not design_id:
        for key, count in counts.items():
            total = circuit.release_cells()[key]
            if count != total:
                raise ValueError(f"expected {total} released designs for {key}, found {count}")
    return [best[k] for k in sorted(best)]


def template_cells(names, pdks):
    """Match pending flat imports to the processes supported by their released class."""
    tree = circuit.topologies()
    available = {(tree[n], p) for n, p in circuit.release_cells()}
    pending = circuit.pending_templates()
    return {(n, p) for n in names for p in pdks
            if (pending[n], p) in available and (n not in circuit.blocks() or p == "sky130")}


def preview(name, pdk):
    """Pick central grid values without manufacturing a design ID or simulation results."""
    category = circuit.pending_templates()[name]
    phase = next(ph for ph in circuit.PHASES if (ANAKIM / "data/releases" / ph / f"{category}.csv.gz").exists())
    sizes = {}
    for axis, values in parameters.axes(name, pdk).items():
        sizes.update(zip(axis, values[(len(values) - 1) // 2], strict=True))
    return Design(phase, category, name, pdk, None, sizes)


@dataclass
class _Block:
    design: Design
    network: circuit.Circuit
    gds: Path
    schematic: str
    record: dict


def _generate(row, out, common_centroid, short_wires, *, refine_wires=False, replay=None, recipe=None):
    tech = TECHS[row.pdk]
    models = json.loads((ANAKIM / "data/releases" / row.phase / "models.json").read_text())
    model = models[row.pdk]
    if row.pdk == ICS55.name and model["revision"] != ICS55_REVISION:
        raise ValueError("unexpected ICsprout55 process revision")
    if model["size_unit"] != tech.size_unit or model["length_nm"] != tech.length:
        raise ValueError(f"{row.pdk} geometry differs from the release model")
    c = circuit.load(row.topology, row.pdk, row.sizes)
    reference.check_instances(c)
    dut = Path("circuits") / c.category / c.topology / "dut.sp"
    source_sha256 = sha256((ANAKIM / dut).read_bytes()).hexdigest()
    ref = reference.spice(c.topology, c.sizes, c.ports, model["length_nm"] / 1000, fin_pitch_nm=tech.fin_pitch)
    inputs = plans.inputs(row, c, tech, source_sha256, model["revision"], common_centroid, short_wires,
                          refine_wires=refine_wires)
    if replay is not None:
        if recipe is not None:
            raise ValueError("exact replay cannot change the recipe")
        selected = plans.restore(c, tech, replay, inputs)
    elif recipe is not None:
        selected = plans.realize(c, tech, recipe, common_centroid=common_centroid)
    else:
        selected = placement.select_plan(c, tech, common_centroid=common_centroid, short_wires=short_wires,
                                         refine_wires=refine_wires)
    work = out / row.pdk / c.category / c.topology
    work.mkdir(exist_ok=True, parents=True)
    result = work / "result.json"
    result.unlink(missing_ok=True)
    plan = work / "plan.json"
    plan.unlink(missing_ok=True)
    gds = work / f"{c.topology}.gds"
    geometry = layout.emit_gds(c, tech, gds, selected)
    gds_sha256 = sha256(gds.read_bytes()).hexdigest()
    if replay is not None and gds_sha256 != replay["gds_sha256"]:
        raise ValueError("replayed GDS hash differs from saved plan")
    parameters.check_readback(c, tech, gds, geometry)
    if selected.channel.detail:
        from anakim_layout.verification import channel
        channel.check(gds, tech, selected)
    snapshot = plans.snapshot(c, selected, inputs, gds_sha256)
    plan.write_text(json.dumps(snapshot, indent=2, allow_nan=False) + "\n")
    record = dict(**asdict(row), length_nm=tech.length, size_unit=tech.size_unit, model_revision=model["revision"],
                  source=str(dut), source_sha256=source_sha256, plan=plan.name,
                  plan_sha256=sha256(plan.read_bytes()).hexdigest(),
                  left_out=c.left_out, gds=gds.name, gds_sha256=gds_sha256,
                  short_wires=inputs["short_wires"], refine_wires=refine_wires, **geometry)
    return _Block(row, c, gds, ref, record)


def _report(block, out, drc, lvs):
    row, c, gds, record = block.design, block.network, block.gds, block.record
    passed = drc["clean"] and lvs["clean"]
    record.update(drc=drc, lvs=lvs, passed=passed)
    result = gds.parent / "result.json"
    result.write_text(json.dumps(record, indent=2) + "\n")
    retry = ({k: lvs[k] for k in ("resistor_tolerance", "deck_sha256")} if "resistor_tolerance" in lvs else None)
    return dict(pdk=row.pdk, category=c.category, topology=c.topology, design_id=row.design_id,
                functional_corners=sum(x == "functional" for x in row.corners.values()) if row.corners else None,
                mos=len(c.mos), fingers=sum(m.fingers for m in c.mos),
                resistors=sum(p.kind == "R" for p in c.passives), capacitors=sum(p.kind == "C" for p in c.passives),
                width_nm=record["width_nm"], height_nm=record["height_nm"], area_um2=record["area_um2"],
                routing_tracks=record["routing_tracks"], channel_nm=record["channel_nm"],
                symmetry_pairs=len(record["symmetry_pairs"]), gds_sha256=record["gds_sha256"],
                drc_rules=drc.get("rules"), drc_violations=sum(drc["violations"].values()) if not drc["error"] else None,
                drc_clean=drc["clean"], lvs_clean=lvs["clean"], passed=passed,
                gds=str(gds.relative_to(out)), report=str(result.relative_to(out)), stricter_lvs=retry)


def build(row: Design, out: Path, *, common_centroid=None, short_wires=None, refine_wires=None,
          replay=None, recipe=None) -> dict:
    """Verify one selected layout, exact replay or experimental placement recipe."""
    settings = plans.header(replay) if replay is not None else {}
    if common_centroid is None:
        common_centroid = settings.get("common_centroid", True)
    if short_wires is None:
        short_wires = settings.get("short_wires", False)
    if refine_wires is None:
        refine_wires = settings.get("refine_wires", False)
    block = _generate(row, out, common_centroid, short_wires, refine_wires=refine_wires,
                      replay=replay, recipe=recipe)
    tech, c, work = TECHS[row.pdk], block.network, block.gds.parent
    drc = verify.drc(tech, block.gds, work)
    lvs = verify.lvs(tech, block.gds, block.schematic, verify.finger_groups(c, tech), c.ports, work)
    return _report(block, out, drc, lvs)


def groups(designs, limit):
    """Bound both block count and the number of devices in one DRC array."""
    group, count = [], 0
    for row in sorted(designs, key=lambda d: d.pdk):
        size = len(circuit.graph(row.topology)["instances"])
        if group and (len(group) == limit or group[0].pdk != row.pdk or count + size > 2048):
            yield group
            group, count = [], 0
        group.append(row)
        count += size
    if group:
        yield group


def build_group(rows, out, *, common_centroid=True, short_wires=False, refine_wires=False, preferred=(), replay=None):
    """Share KLayout startups while preserving one GDS, reference and LVS database per block."""
    def refine(row):
        return short_wires or (row.topology, row.pdk) in preferred

    if len(rows) == 1:
        return [build(rows[0], out, common_centroid=common_centroid, short_wires=refine(rows[0]),
                      refine_wires=refine_wires, replay=replay)]
    if replay is not None:
        raise ValueError("exact replay requires one design")
    pdk, = {row.pdk for row in rows}
    tech = TECHS[pdk]
    directory = Path("batches") / pdk / rows[0].topology
    work = out / directory
    work.mkdir(parents=True, exist_ok=True)
    array, blocks, cases, members = batch.BlockArray(), [], [], {}
    for row in rows:
        block = _generate(row, out, common_centroid, refine(row), refine_wires=refine_wires)
        blocks.append(block)
        offset = array.add(block.gds)
        members[row.topology] = dict(offset_um=offset, gds_sha256=block.record["gds_sha256"])
        (block.gds.parent / "reference.cir").write_text(block.schematic)
        cases.append((block.gds.with_suffix(""), block.network))
    path = work / "blocks.gds"
    array.write(path)
    (work / "members.json").write_text(json.dumps(members, indent=2) + "\n")
    drc = verify.drc(tech, path, work, timeout=1800)
    drc.update(batch=str(directory), array_sha256=sha256(path.read_bytes()).hexdigest())
    results = batch.run_lvs(tech, work, cases, library=True)
    return [_report(block, out, drc, lvs) for block, lvs in zip(blocks, results, strict=True)]
