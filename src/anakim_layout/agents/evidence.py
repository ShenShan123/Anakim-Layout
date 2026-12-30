"""Pin worker inputs, check the actual artifacts and isolate independent replays."""

from dataclasses import asdict
import re
import shutil
import subprocess
from pathlib import Path
import xml.etree.ElementTree as ET

from anakim_layout import build, circuit, plans
from anakim_layout.tech import TECHS
from anakim_layout.verification import controls, klayout

from . import electrical, interface, media, policy
from .store import digest, file_hash, lock, read, write


def pins(design, settings):
    tech = TECHS[design.pdk]
    executable = shutil.which(klayout.KLAYOUT)
    if not executable:
        raise RuntimeError("KLayout is required")
    package = Path(build.__file__).parent
    files = [*package.glob("*.py"), *package.glob("devices/*.py"), *package.glob("config/*.json"),
             *package.glob("verification/*.py"), *package.glob("agents/*.py")]
    files = [p for p in files if p.name not in ("views.py", "cli.py", "__main__.py", "review.py")]
    directory = circuit.ANAKIM / "data/releases" / design.phase
    data = [directory / "graphs.json", directory / "models.json", directory / (design.category + ".csv.gz"),
            circuit.ANAKIM / "circuits" / design.category / design.topology / "dut.sp"]
    data += list((circuit.ANAKIM / "configs/spaces").glob("*module*.json"))
    result = dict(klayout=subprocess.check_output([executable, "-v"], text=True, timeout=15).strip(),
                  binary_sha256=file_hash(Path(executable)), decks=klayout.deck_info(tech),
                  process=digest(asdict(tech)), gdstk=plans.gdstk.__version__,
                  checker=digest({str(p.relative_to(package)): file_hash(p) for p in files}),
                  source={str(p.relative_to(circuit.ANAKIM)): file_hash(p) for p in data})
    if settings["electrical"]:
        result["electrical"] = electrical.fingerprint(design, settings["corners"])
    return result


def check_pins(manifest):
    current = pins(circuit.Design(**manifest["design"]), manifest)
    if digest(current) != digest(manifest["pins"]):
        changed = sorted(k for k in current if digest(current[k]) != digest(manifest["pins"].get(k)))
        raise RuntimeError(f"session inputs changed: {changed}")


def negative_controls(root, pins, tech):
    """Share controls only for the same implementation, decks, tools and process."""
    key = digest({k: v for k, v in pins.items() if k not in ("source", "electrical")})
    directory = root.parent / ".anakim-controls" / key
    path = directory / "checks.json"
    with lock(directory / "check.lock"):
        if path.exists():
            data = read(path)
            if data["key"] != key or digest(data["checks"]) != data["digest"]:
                raise RuntimeError("invalid negative control evidence")
        else:
            checks = controls.check(tech)
            data = dict(key=key, checks=checks, digest=digest(checks))
            write(path, data)
        return data


def block(root, manifest):
    d = manifest["design"]
    return root / d["pdk"] / d["category"] / d["topology"]


def preview(root, design, short, *, spec=None, parent=None, action=None):
    from anakim_layout import actions

    b = build._generate(design, root, True, short, recipe=spec)
    path = b.gds.with_name("plan.json")
    plan = plans.read(path)
    actions.check_requirements(b.network, TECHS[design.pdk], plan["placement"], b.record)
    geometry = path.with_name("geometry.json")
    write(geometry, b.record)
    return dict(id=b.record["gds_sha256"], gds_sha256=b.record["gds_sha256"],
                plan_sha256=file_hash(path), geometry_sha256=file_hash(geometry),
                recipe_sha256=digest(plan["placement"]), reference_sha256=digest(b.schematic),
                parent=parent, action=action, metrics={k: b.record[k] for k in policy.GEOMETRY},
                physical={"status": "pending"}, simulation={"status": "pending"}), plan


def load(root, manifest, candidate):
    directory = block(root / "candidates" / candidate["id"], manifest)
    plan = directory / "plan.json"
    gds = directory / (manifest["design"]["topology"] + ".gds")
    geometry = directory / "geometry.json"
    if (file_hash(plan) != candidate["plan_sha256"] or file_hash(gds) != candidate["gds_sha256"]
            or file_hash(geometry) != candidate["geometry_sha256"]):
        raise RuntimeError("candidate plan, GDS or readback changed")
    return plans.read(plan), read(geometry), gds


def scene(directory, manifest, plan, geometry):
    path = directory / geometry["gds"]
    return media.Scene(media.Frame(geometry["gds_sha256"], path, TECHS[manifest["design"]["pdk"]], plan, geometry))


def screen(manifest, directory, plan, candidate):
    errors = policy.violations(manifest, candidate["metrics"], plan["placement"])
    if "locks" in manifest:
        preview = scene(directory, manifest, plan, read(directory / "geometry.json"))
        errors.extend(interface.violations(manifest, preview))
    return errors


def check_files(root, record):
    if not record.get("evidence"):
        raise RuntimeError("missing evidence")
    for path, expected in record["evidence"].items():
        if file_hash(root / record["directory"] / path) != expected:
            raise RuntimeError(f"stale evidence: {path}")


def validate(root, manifest, candidate):
    load(root, manifest, candidate)
    for key in ("physical", "simulation", "refinement", "extraction"):
        record = candidate.get(key, {})
        if record.get("status") in ("pass", "failed"):
            check_files(root, record)


def markers(report):
    """KLayout stores marker coordinates in micrometres, including edge pairs."""
    result = []
    for item in ET.parse(report).iter("item"):
        rule = item.findtext("category", "").strip("'")
        points = re.findall(r"(-?[\d.]+),(-?[\d.]+)", " ".join(item.itertext()))
        entry = {"rule": rule, "cell": item.findtext("cell")}
        if points:
            xs, ys = zip(*[(round(float(x)*1000), round(float(y)*1000)) for x, y in points])
            entry["bounds_nm"] = [min(xs), min(ys), max(xs), max(ys)]
        result.append(entry)
        if len(result) >= 16:
            break
    return result


def physical(root, manifest, candidate, out):
    from anakim_layout import actions

    design = circuit.Design(**manifest["design"])
    plan, _, _ = load(root, manifest, candidate)
    result = build.build(design, out, replay=plan)
    directory = block(out, manifest)
    report = read(directory / "result.json")
    files = ["plan.json", "result.json", "drc.lyrdb", "drc.log", "reference.cir", "lvs.log",
             "lvs.lvsdb", "extracted.cir", report["gds"]]
    if result.get("stricter_lvs"):
        files += ["initial/lvs.log", "initial/lvs.lvsdb", "initial/extracted.cir", "strict.lvs"]
    hashes = {p: file_hash(directory / p) for p in files if (directory / p).is_file()}
    drc, lvs = report["drc"], report["lvs"]
    errors = [e for e in (drc["error"], lvs["error"]) if e]
    if missing := set(files) - hashes.keys():
        errors.append(f"missing reports: {sorted(missing)}")
    if (digest((directory / "reference.cir").read_text()) != candidate["reference_sha256"]
            or report["gds_sha256"] != candidate["gds_sha256"] or hashes.get(report["gds"]) != candidate["id"]
            or any(candidate["metrics"][k] != report[k] for k in policy.GEOMETRY)
            or digest(plans.read(directory / "plan.json")) != digest(plan)):
        errors.append("independent replay changed the reference, GDS, geometry or routing")
    c = circuit.load(design.topology, design.pdk, design.sizes)
    actions.check_requirements(c, TECHS[design.pdk], plan["placement"], report)
    violations = []
    if "locks" in manifest:
        violations = interface.violations(manifest, scene(directory, manifest, plan, report))
        if policy.violations(manifest, report, plan["placement"]) + violations != candidate["violations"]:
            errors.append("interface or constraints changed on replay")
    if not errors and drc.get("rules") != klayout.RULE_COUNTS[design.pdk]:
        errors.append("incomplete DRC report")
    passed = (result["passed"] and report["passed"] and drc["clean"] and not drc["violations"]
              and lvs["clean"] and lvs["matched"] and not lvs["reasons"])
    return dict(status="inconclusive" if errors else "pass" if passed else "failed",
                stage="drc" if not drc["clean"] else "lvs" if not lvs["clean"] else "physical",
                directory=str(directory.relative_to(root)), evidence=hashes, errors=errors, drc=drc,
                interface_violations=violations,
                markers=markers(directory / "drc.lyrdb") if drc["violations"] else [],
                lvs={k: lvs.get(k) for k in ("clean", "error", "reasons", "resistor_tolerance", "deck_sha256")})


def execute(root, manifest, candidate, job, out):
    """One attempt runs with its own process group, output directory and logs."""
    check_pins(manifest)
    validate(root, manifest, candidate)
    changes = {}
    stage = job["stage"]
    if job["confirm"] or candidate["physical"]["status"] != "pass":
        changes["physical"] = physical(root, manifest, candidate, out / "check")
    checked = changes.get("physical", candidate["physical"])
    if checked["status"] == "pass" and stage != "physical":
        directory = out / stage
        sim = electrical.evaluate(root / checked["directory"], directory, corners=manifest["corners"],
                                  refine=job["refine"], extract_only=stage == "extraction",
                                  limits=manifest["limits"])
        sim["directory"] = str(directory.relative_to(root))
        if sim["status"] == "pass":
            check_files(root, sim)
        key = "refinement" if job["refine"] else stage
        changes[key] = sim
        if job["confirm"] and "refinement" in candidate and sim["status"] == "pass":
            directory = out / "refinement"
            refined = electrical.evaluate(root / checked["directory"], directory, corners=manifest["corners"],
                                          refine=True, limits=manifest["limits"])
            refined["directory"] = str(directory.relative_to(root))
            changes["refinement"] = refined
    check_pins(manifest)
    return changes
