"""Trusted Magic and paired SPICE checks for individual verified candidates."""

from collections import defaultdict
from dataclasses import asdict
from functools import lru_cache
from importlib import metadata
import json
import math
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

from anakim_layout import circuit, plans
from anakim_layout.verification import families, klayout, ota, pex, postlayout, printing, rcnet, spice, tools
from .store import digest, file_hash, write

ERRORS = (ValueError, KeyError, TypeError, OSError, ImportError, RuntimeError, subprocess.SubprocessError)


def environment(pdk, out, corners, *, extract_only=False):
    """Resolve executables and technology in the worker, outside the request."""
    if (not corners or len(set(corners)) != len(corners) or set(corners) - set(postlayout.CORNERS)):
        raise ValueError("expected distinct TT, SS or FF corners")
    if pdk not in pex.MAGIC_VARIANTS:
        raise ValueError(f"Magic extraction is unavailable for {pdk}")
    variant = pex.MAGIC_VARIANTS[pdk]
    if directory := os.environ.get("ANAKIM_MAGIC_TECH"):
        root = Path(directory)
    elif directory := os.environ.get("PDK_ROOT"):
        root = Path(directory) / variant / "libs.tech/magic"
    else:
        raise ValueError("set PDK_ROOT or ANAKIM_MAGIC_TECH to use Magic extraction")
    tech = (root / f"{variant}.tech").resolve()
    if not tech.is_file():
        raise ValueError(f"missing compiled technology {tech}")

    simulator = "ngspice" if extract_only else os.environ.get("ANAKIM_SIMULATOR", "ngspice")
    if simulator not in postlayout.SIMULATORS:
        raise ValueError(f"unknown ANAKIM_SIMULATOR {simulator}")
    args = SimpleNamespace(out=out, corners=corners, magic=tools.executable("magic"), simulator=simulator,
                           extractor="magic", lumped_supplies=False)
    if not extract_only:
        setattr(args, simulator, tools.executable(simulator))
    return tech, args


@lru_cache(maxsize=32)
def _conditions(design_json, corners, table_sha256):
    # A worker may simulate several siblings. Never reuse a row after the
    # release table or any field of the resolved design changes.
    design = json.loads(design_json)
    rows = postlayout.conditions([design], corners)
    return {corner: rows[design["design_id"], corner] for corner in corners}


def _rows(design, corners):
    table = circuit.ANAKIM / "data/releases" / design["phase"] / (design["category"] + ".csv.gz")
    return _conditions(json.dumps(design, sort_keys=True), tuple(corners), file_hash(table))


def tool_version(exe, name):
    flag = {"spectre": "-W", "hspice": "-v"}.get(name, "--version")
    version = subprocess.check_output([exe, flag], text=True, timeout=15, stderr=subprocess.STDOUT).strip()
    if not version:
        raise ValueError(f"missing version for {name}")
    return version


def _tool(exe, name):
    version = tool_version(exe, name)
    return dict(sha256=file_hash(exe), version=version)


def fingerprint(design, corners, *, extract_only=False):
    """Pin the scored conditions and solver inputs. Missing tools cannot qualify."""
    if isinstance(design, circuit.Design):
        design = asdict(design)
    try:
        pdk = design["pdk"]
        tech, args = environment(pdk, None, corners, extract_only=extract_only)
        root = circuit.ANAKIM
        release = root / "data/releases" / design["phase"]
        revision = json.loads((release / "models.json").read_text())[pdk]["revision"]
        # Force a fresh checksum check, including the PMOS include under SKY130.
        spice.model_cards.cache_clear()
        cards = {c: digest(spice.model_cards(pdk, c, revision, simulator=args.simulator)) for c in corners}
        rows = _rows(design, corners)
        network = circuit.load(design["topology"], pdk, design["sizes"])
        sources = [Path(mod.__file__) for mod in (postlayout, pex, spice, ota, families, rcnet, printing, tools)]
        source_hashes = {f.name: file_hash(f) for f in sources}
        if network.category == "ota":
            folder = root / "circuits/ota/shared"
            bench = {k: file_hash(folder / f"tb_{k}.sp") for k in ("dc", "ac", "pulse")}
        elif not extract_only:
            bench = families._template(network)
            sources = [*(root / "src/anakim").rglob("*.py"), *(root / "configs/spaces").glob("*.json")]
            source_hashes.update({str(f.relative_to(root)): file_hash(f) for f in sources})
            source_hashes["pandas"] = metadata.version("pandas")
        else:
            bench = None
        solver = None if extract_only else _tool(getattr(args, args.simulator), args.simulator)
        return dict(supported=True, mode="extraction" if extract_only else "simulation",
                    magic=_tool(args.magic, "magic"), **{args.simulator: solver},
                    technology={f.name: file_hash(f) for f in sorted(tech.parent.glob(tech.stem + "*.tech"))},
                    checks_sha256=digest(source_hashes), numpy=metadata.version("numpy"),
                    model_revision=revision, models_sha256=cards, testbench_sha256=digest(bench),
                    conditions_sha256=digest(rows),
                    condition_ids={k: v["condition_id"] for k, v in rows.items()})
    except ERRORS as error:
        return dict(supported=False, reason=str(error))


def _physical(block):
    record = json.loads((block / "result.json").read_text())
    # Only standalone reports from the worker. The session also verifies its
    # journaled evidence hashes before calling this adapter on an older block.
    drc, lvs = record["drc"], record["lvs"]
    if (record["passed"] is not True or drc["clean"] is not True or lvs["clean"] is not True
            or drc["error"] or lvs["error"] or drc["violations"] or lvs["reasons"] or "batch" in drc
            or drc["rules"] != klayout.RULE_COUNTS[record["pdk"]]
            or record["gds"] != record["topology"] + ".gds" or record["plan"] != "plan.json"):
        raise ValueError("a verified standalone block is required")
    paths = ["reference.cir", "extracted.cir", "drc.lyrdb", "lvs.lvsdb", "lvs.log", "result.json",
             "plan.json", record["gds"]]
    if any(Path(p).name != p or not (block / p).stat().st_size for p in paths):
        raise ValueError("missing physical evidence")
    hashes = {name: file_hash(block / name) for name in paths}
    plan = plans.read(block / "plan.json")
    if (hashes["plan.json"] != record["plan_sha256"] or hashes[record["gds"]] != record["gds_sha256"]
            or plan["gds_sha256"] != record["gds_sha256"]
            or any(plan["inputs"][k] != record[k] for k in ("phase", "pdk", "category", "topology", "sizes",
                                                              "design_id", "model_revision", "source_sha256"))):
        raise ValueError("physical evidence does not match the plan")
    return {k: record[k] for k in circuit.Design.__annotations__}, hashes


def _network(out, prepared):
    """Report port loads from flat.ext and the verified distributed RC graph separately."""
    c, _, post, probes, stats = prepared
    work = out / c.pdk / c.topology
    directory = work / ("pex_lumped" if stats.get("lumped_nets") else "pex")
    ext = (directory / "flat.ext").read_text()
    # The substrate and Magic-internal nodes have no direct named-port measurement.
    named = {line.split()[1].strip('"') for line in ext.splitlines() if line.startswith("node ")}
    ports = sorted(named.intersection(c.ports))
    loads = pex._capacitances(ext, set(ports))
    wires, caps = [], []
    for line in post.splitlines():
        if line.startswith("R") and not line.startswith("Rstrip"):
            _, a, b, value = line.split()
            wires.append([a, b, float(value)])
        elif line.startswith("C") and not line.startswith("Cunit"):
            _, a, b, value = line.split()
            caps.append([a, b, float(value[:-1]) * {"f": 1, "p": 1000}[value[-1]]])
    root = rcnet._components([(a, b) for a, b, _ in wires], c.ports)
    names = {root(node): name for name, node in probes.items()}
    coupling = defaultdict(float)
    for a, b, ff in caps:
        x, y = names.get(root(a)), names.get(root(b))
        if x and y and x != y:
            coupling[tuple(sorted([x, y]))] += ff
    count = defaultdict(int)
    for a, _, _ in wires:
        if name := names.get(root(a)):
            count[name] += 1
    if (len(wires) != stats["wire_r"] or len(caps) != stats["wire_c"]
            or not 0 <= stats["distributed_nets"] <= stats["magic_nets"] or not stats["magic_nets"]):
        raise ValueError("invalid extraction coverage")
    write(directory / "rc_graph.json", dict(probes=probes, resistors_ohm=wires, capacitances_ff=caps,
                                           coupling_ff=[[a, b, ff] for (a, b), ff in sorted(coupling.items())]))
    return stats | dict(cap_ff=loads, wire_segments=dict(count), lumped_nets=stats.get("lumped_nets", "").split(),
                        graph=str((directory / "rc_graph.json").relative_to(out)))


def _traces(out, prepared, row):
    """Link numeric measurements to the exact selected pre/post sweep and columns."""
    c, pre, post, mapping, _ = prepared
    corner = row["corner"]
    directory = out / c.pdk / c.topology / corner
    refined = row.get("refined", False)
    traces = []
    for side in ("pre", "post"):
        work = (directory / "refined" if refined else directory) / side

        def trace(file, axis, signals, windows, step=None):
            path = work / file
            traces.append(dict(path=str(path.relative_to(out)), sha256=file_hash(path), side=side, corner=corner,
                               condition_id=row["condition_id"], axis=axis, probes=signals, windows=windows,
                               max_step_s=step))

        if c.category == "ota":
            trace("dc.dat", "dc_v", ["i(vout)", "i(vsup)"], {})
            for file in ("ac.dat", "rail.dat"):
                trace(file, "frequency_hz", ["vdb(out)"], {})
            pulse = dict(column=1, op="difference", limits=[.4e-9, 3e-9])
            trace("pulse.dat", "time_s", ["v(out)"], {"pulse_swing_v": pulse}, 1e-10)
        else:
            dut, probes = (pre, {n: n for n in mapping}) if side == "pre" else (post, mapping)
            _, sweep, signals, measures = families.deck(c, "", dut, probes, float(row["vdd_v"]),
                                                        float(row["temperature_c"]), refine=refined)
            windows = {metric: dict(column=i+1, op=op, limits=limits) for metric, (i, op, limits) in measures.items()}
            transient = sweep[0] == "tran"
            trace("traces.dat", "time_s" if transient else "dc_v", signals, windows,
                  families._number(sweep[4]) if transient else None)
    write(directory / "traces.json", traces)
    return traces


def _qualify(report, limits):
    """Require an independently functional schematic and extracted result at every corner."""
    rows = report["measurements"]
    if set(rows) != set(report["corners"]):
        raise ValueError("missing electrical corners")
    failures = report["errors"]
    for corner, row in rows.items():
        if (row["reproduced"] is not True or row["pre_functionality"] != "functional"
                or row["post_functionality"] != "functional"):
            failures.append(dict(corner=corner, rule="paired_function", reproduced=row["reproduced"],
                                 pre=row["pre_functionality"], post=row["post_functionality"]))
        if "post_tone1_v" in row and "post_tone2_v" in row:
            row["post_weakest_tone_v"] = min(row["post_tone1_v"], row["post_tone2_v"])
        for port, load in report["extraction"]["cap_ff"].items():
            row[f"post_{port.lower()}_parasitic_ff"] = load
        report["margins"][corner] = {}
    # Supply a default only for quantities whose preferred direction is known.
    # The worker computes all other worst corners from the user's goal.
    min_metrics = {"gm_s", "gain_db", "unity_hz", "bw_hz", "psrr_1khz_db", "decision_margin_v",
                   "min_step_lsb", "tone1_v", "tone2_v", "weakest_tone_v"}
    max_metrics = {"supply_power_w", "max_error_v", "max_error_lsb", "hold_error_v", "reset_error_v",
                   "ripple_v", "im3_v"} | {p.lower() + "_parasitic_ff" for p in report["extraction"]["cap_ff"]}
    for metric in sorted(min_metrics | max_metrics | limits.keys()):
        lower = metric in min_metrics
        if metric in limits:
            limit = limits[metric]
            if not isinstance(limit, dict) or list(limit) not in (["min"], ["max"]):
                raise ValueError(f"invalid limit for {metric}")
            lower = "min" in limit
            threshold = next(iter(limit.values()))
            if type(threshold) not in (int, float) or not math.isfinite(threshold):
                raise ValueError(f"invalid threshold for {metric}")
        values = {c: row.get("post_" + metric) for c, row in rows.items()}
        if not all(type(v) in (int, float) and math.isfinite(v) for v in values.values()):
            if metric in limits:
                raise ValueError(f"missing finite metric {metric} at a requested corner")
            continue
        worst = (min if lower else max)(values, key=values.get)
        report["worst"][metric] = values[worst]
        report["worst_corners"][metric] = worst
        if metric in limits:
            for c, actual in values.items():
                margin = actual - threshold if lower else threshold - actual
                report["margins"][c][metric] = margin
                if margin < 0:
                    failures.append(dict(corner=c, rule=metric, expected=limit, actual=actual, margin=margin))
    report["status"] = "failed" if failures else "pass"


def evaluate(block, out, *, corners, refine=False, extract_only=False, limits=None):
    """Use a fresh destination for each attempt, including every retry and confirmation."""
    block, out = Path(block), Path(out)
    report = dict(status="inconclusive", stage="extraction", corners=list(corners), refine=refine,
                  measurements={}, worst={}, worst_corners={}, margins={}, traces=[], errors=[], evidence={})
    try:
        out.mkdir(parents=True)
    except OSError as error:
        report["errors"].append(dict(rule="destination", message=str(error)))
        return report
    try:
        design, physical = _physical(block)
        pdk, name = design["pdk"], design["topology"]
        report.update(design_id=design["design_id"], gds_sha256=physical[name + ".gds"], physical=physical)
        if extract_only and refine:
            raise ValueError("extraction alone cannot refine simulations")
        tech, args = environment(pdk, out, corners, extract_only=extract_only)
        pins = fingerprint(design, corners, extract_only=extract_only)
        if not pins["supported"]:
            raise ValueError(pins["reason"])
        report["inputs"] = pins
        conditions = _rows(design, corners)
        prepared = postlayout.prepare(block, tech, args)
        work = out / pdk / name
        report["extraction"] = _network(out, prepared)
        if extract_only:
            report["deferred_limits"] = limits or {}
            report["status"] = "pass"
        else:
            report["stage"] = "simulation"
            if refine and (design["category"] == "ota" or design["category"] in families.dataset()[0].SPAN):
                raise ValueError("fourfold timestep refinement requires a non-OTA transient bench")
            for corner in corners:
                row = postlayout.run_corner(prepared, conditions[corner], args, refine_first=refine)
                if (row["corner"] != corner or row["condition_id"] != pins["condition_ids"][corner]
                        or row["design_id"] != design["design_id"] or row["gds_sha256"] != report["gds_sha256"]
                        or row != json.loads((work / corner / "result.json").read_text())):
                    raise ValueError(f"inconsistent simulation result at {corner}")
                report["measurements"][corner] = row
                report["traces"].extend(_traces(out, prepared, row))
            _qualify(report, {} if limits is None else limits)
        if (_physical(block)[1] != physical or pins != fingerprint(design, corners, extract_only=extract_only)):
            raise ValueError("input evidence changed during evaluation")
    except ERRORS as error:
        report["status"] = "inconclusive"
        report["errors"].append(dict(rule=report["stage"], message=str(error)))
    report["evidence"] = {str(p.relative_to(out)): file_hash(p) for p in sorted(out.rglob("*")) if p.is_file()}
    write(out / "electrical.json", report)
    return report
