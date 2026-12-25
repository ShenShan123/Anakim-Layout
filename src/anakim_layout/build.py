"""Select release designs, build complete blocks, and record the verification evidence."""

from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path

from anakim_layout import circuit, layout, reference
from anakim_layout.verification import klayout as verify
from anakim_layout.circuit import ANAKIM, Design
from anakim_layout.tech import TECHS


def _rank(row: Design):
    """Prefer more functional corners, MIM-capable sizes and smaller converter arrays."""
    v = row.sizes
    minimum_ff = TECHS[row.pdk].mim["minimum"] * 1e15
    small = sum(v[k] < minimum_ff for k in ("cff", "outff") if k in v)
    if "cpf" in v and v["cpf"] * 1000 < minimum_ff:
        small += 1
    return (-sum(x == "functional" for x in row.corners.values()), small,
            v.get("flypf", 0) + v.get("outpf", 0), row.design_id)


def select(category, names, pdks, design_id=None) -> list[Design]:
    """Read each class table once and select a deterministic sizing per topology and process."""
    best = {}
    for row in circuit.released(category, names, pdks, design_id):
        key = row.topology, row.pdk
        if key not in best or _rank(row) < _rank(best[key]):
            best[key] = row
    expected = {(name, pdk) for name in names for pdk in pdks}
    if expected != best.keys():
        raise ValueError(f"no matching design for {sorted(expected - best.keys())}")
    return [best[k] for k in sorted(best)]


def build(row: Design, out: Path) -> dict:
    """Check one actual GDS against the independent template-derived schematic."""
    tech = TECHS[row.pdk]
    models = json.loads((ANAKIM / "data/releases" / row.phase / "models.json").read_text())
    model = models[row.pdk]
    if model["size_unit"] != "nm" or model["length_nm"] != tech.length:
        raise ValueError(f"{row.pdk} geometry differs from the release model")
    c = circuit.load(row.topology, row.pdk, row.sizes)
    reference.check_instances(c)
    dut = Path("circuits") / c.category / c.topology / "dut.sp"
    ref = reference.spice(c.topology, c.sizes, c.ports, model["length_nm"] / 1000)
    work = out / row.pdk / c.category / c.topology
    work.mkdir(exist_ok=True, parents=True)
    result = work / "result.json"
    result.unlink(missing_ok=True)
    gds = work / f"{c.topology}.gds"
    geometry = layout.write_gds(c, tech, gds)
    drc = verify.drc(tech, gds, work)
    lvs = verify.lvs(tech, gds, ref, verify.finger_groups(c, tech), c.ports, work)
    passed = drc["clean"] and lvs["clean"]
    record = dict(**asdict(row), length_nm=tech.length, model_revision=model["revision"],
                  source=str(dut), source_sha256=sha256((ANAKIM / dut).read_bytes()).hexdigest(),
                  left_out=c.left_out, gds=gds.name, gds_sha256=sha256(gds.read_bytes()).hexdigest(),
                  **geometry, drc=drc, lvs=lvs, passed=passed)
    result.write_text(json.dumps(record, indent=2) + "\n")
    return dict(pdk=row.pdk, category=c.category, topology=c.topology, design_id=row.design_id,
                functional_corners=sum(x == "functional" for x in row.corners.values()),
                mos=len(c.mos), fingers=sum(m.fingers for m in c.mos),
                resistors=sum(p.kind == "R" for p in c.passives), capacitors=sum(p.kind == "C" for p in c.passives),
                width_nm=geometry["width_nm"], height_nm=geometry["height_nm"], area_um2=geometry["area_um2"],
                routing_tracks=geometry["routing_tracks"], channel_nm=geometry["channel_nm"],
                drc_rules=drc.get("rules"), drc_violations=sum(drc["violations"].values()) if not drc["error"] else None,
                drc_clean=drc["clean"], lvs_clean=lvs["clean"], passed=passed,
                gds=str(gds.relative_to(out)), report=str(result.relative_to(out)))
