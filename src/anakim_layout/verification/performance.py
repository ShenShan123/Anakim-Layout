"""Run the complete Anakim analog performance benches on a verified physical core."""

from functools import lru_cache
from hashlib import sha256
import json
import math
import re
import shutil

import numpy as np
import pandas as pd

from anakim_layout import circuit
from anakim_layout.circuit import ANAKIM
from anakim_layout.tech import TECHS
from . import channel_rc, families, parameters, pex, postlayout, printing, rcnet, spice, tools

TEMPERATURES = {"TT": 25, "SS": 125, "FF": -40}
CATEGORIES = ("ota", "opamp", "bandgap", "ldo")


def trial_design(inputs):
    """Validate a local sizing without assigning it a published design ID."""
    top, pdk, kind = (inputs[k] for k in ("topology", "pdk", "category"))
    if (inputs["phase"] != "phase1" or inputs["design_id"] is not None or kind not in CATEGORIES
            or pdk not in TECHS or circuit.topologies().get(top) != kind
            or (top, pdk) not in circuit.release_cells()):
        raise ValueError("expected a sizing trial for a released analog pair")
    sizes = inputs["sizes"]
    manifest = json.loads((ANAKIM / "data/releases/phase1/manifest.json").read_text())
    if (sizes.keys() != manifest["variables"][kind].keys()
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in sizes.values())):
        raise ValueError("invalid trial sizing fields")
    for axis, options in parameters.axes(top, pdk).items():
        if tuple(sizes[key] for key in axis) not in options:
            raise ValueError(f"illegal trial size for {axis}")
    # The fixture bias and external summing gain can vary without changing a mask.
    space = parameters._config("transient")
    if "vb" in sizes:
        low, high = (parameters._config("icsprout55")["bias_vdd"] if pdk == "icsprout55"
                     else space["bias_vdd"][pdk])
        if not low <= sizes["vb"] <= high:
            raise ValueError("illegal trial bias")
    if "kptat" in sizes and sizes["kptat"] not in space["classes"][kind]["grid"]["kptat"]:
        raise ValueError("illegal trial reference gain")
    return circuit.Design("phase1", kind, top, pdk, None, sizes)


@lru_cache
def _dataset():
    benches = families.dataset()[-1]
    from anakim.dataset import specifications, updates
    from anakim.performance import transient
    from anakim.simulation import performance, sweep
    return benches, performance, specifications, sweep, transient, updates


def assess(category, measurements):
    """Require every applicable measurement, functional check and released PVT."""
    _, _, specifications, _, _, _ = _dataset()
    if (category not in CATEGORIES or len(measurements) != len(TEMPERATURES)
            or {r["corner"]: r["temperature_c"] for r in measurements} != TEMPERATURES
            or len({r["vdd_v"] for r in measurements}) != 1):
        raise ValueError("incomplete or inconsistent analog corners")
    rows = pd.DataFrame(measurements)
    rules = specifications.limits()[category]
    for rule in rules:
        if rule.metric not in rows:
            rows[rule.metric] = np.nan
    missing, outside = specifications.performance_status(category, rows)
    results = []
    for i, obs in enumerate(measurements):
        bad, absent = [], []
        for rule in rules:
            if rule.pvt == "nominal" and obs["corner"] != "TT":
                continue
            value = rows.at[i, rule.metric]
            if pd.isna(value) or not np.isfinite(value):
                absent.append(rule.metric)
            elif not specifications.check_metric(rule, float(value), obs["vdd_v"]):
                bad.append(rule.metric)
        if (len(absent), len(bad)) != (missing[i], outside[i]):
            raise ValueError("constraint counts disagree with dataset")
        passed = obs["functionality"] == "functional" and not (bad or absent or obs.get("errors"))
        results.append(dict(obs, missing=absent, outside=bad, passed=passed))
    return results


def _feedback(core, probes, c):
    """Break the upper divider arm or, for active and lead feedback, the sensing gate."""
    lines = core.splitlines()
    distributed = core.startswith((".subckt flat ", ".subckt channel_rc "))
    wires = [line.split()[1:3] for line in lines if distributed and line.startswith("R")
             and not line.startswith("Rstrip")]
    root = rcnet._components(wires, set(c.ports))
    targets = []
    if c.topology == "ag_active" or any(p.name == "CLEAD" for p in c.passives):
        # A lead capacitor and the resistor can land on different RC segments.
        # Preserve both branches by probing their common receiving gate.
        for i, line in enumerate(lines):
            if (line.startswith(("M", "X")) and not line.startswith("Xdut ")
                    and root(line.split()[2]) == root(probes["FB"])):
                targets.append((i, 2))
    else:
        for i, line in enumerate(lines):
            if line.startswith("Rstrip" if distributed else "R"):
                for end in (1, 2):
                    if root(line.split()[end]) == "OUT":
                        targets.append((i, end))
    sources = {lines[i].split()[end] for i, end in targets}
    if len(sources) != 1:
        raise ValueError("ambiguous feedback probe")
    source, = sources
    for i, end in targets:
        fields = lines[i].split()
        fields[end] = "loop_sense"
        lines[i] = " ".join(fields)
    lines.insert(-2, f"Vloop {source} loop_sense 0")
    return "\n".join(lines)


def _bench(test, path, c, core, probes, *, dc_controls=False):
    _, _, _, sweep, _, _ = _dataset()
    if test == "ldo_loop":
        core = _feedback(core, probes, c)
    text = path.read_text().replace("$top", "device")
    if dc_controls and test == "opamp_range":
        # Match Anakim's high-gain solver controls. A purely DC sweep can
        # eliminate passive wire junctions exactly before solving the DUT.
        if c.pdk in pex.MAGIC_VARIANTS:
            core = rcnet.dc_network(core)
        text = re.sub(r"^\.option kcltest=1 .*",
                      ".option kcltest=1 itl1=300 absvdc=1e-10 relvdc=1e-9 "
                      "dv=0.025 converge=1 absi=1e-14 reli=1e-7", text, flags=re.M)
    wrapper, boundary = families._wrapper(c, printing._nodes(core), behavior=lambda s: s)
    if test.endswith("_functional"):
        text = text.replace(path.parent.name + "\n", "device\n")
        probes = {k: printing._nodes(v) for k, v in probes.items()}
        text = re.sub(r"v\(x\w+\.\w+\)", lambda m: families._probe(m[0], c, probes, boundary), text)
    if test == "ldo_loop":
        text = text.replace("vsource=xdut.vloop", "vsource=xdut.xcore.vloop")
    if not re.search(r"^X.+ device$", text, re.M):
        raise ValueError(f"unbound testbench {test}")
    return "\n".join([*wrapper, sweep.render_sweep(text, {1: c.sizes})])


def decks(work, c, core, probes, stats, *, rc=False, dc_controls=False):
    """Reuse one set of verified model cards per corner. Only the DUT changes."""
    benches, perf, _, _, _, _ = _dataset()
    tests = {test: _bench(test, path, c, core, probes, dc_controls=dc_controls)
             for test, path in benches.inputs(ANAKIM, c.category).items()}
    tasks = []
    for corner, temp in TEMPERATURES.items():
        cfg, cards = spice.model_cards(c.pdk, corner, stats["model_revision"], (), "hspice", rc=rc)
        vd = cfg["nominal_vdd_v"]
        model = work / f"{corner}.inc"
        model.write_text(".option ingold=2 numdgt=10 nopage brief=1\n" + cards + "\n")
        header = perf.header(c.pdk, corner, temp, vd, f'.include "{model.name}"')
        for test, body in tests.items():
            if test in perf.NOMINAL and corner != "TT":
                continue
            stem = f"{corner}_{test}"
            (work / f"{stem}.sp").write_text(header + body)
            tasks.append((stem, corner, test))
    return vd, tasks


def execute(work, tasks, hspice):
    """Run independent input decks in one local HSPICE interactive session."""
    commands = ["set outflag true"]
    for stem, _, _ in tasks:
        commands.extend([f"load {stem}.sp", "run"])
    (work / "run.cmd").write_text("\n".join([*commands, "quit", ""]))
    for attempt in range(3):
        try:
            log = tools.run(work, "hspice.log", [hspice, "-I", "-L", "run.cmd"], timeout=1200)
            break
        except RuntimeError:
            path = work / "hspice.log"
            failed = path.read_text(errors="replace")
            if (attempt == 2 or "Check out HSPICE license failed" not in failed
                    or "PrimeSim HSPICE --" in failed):
                raise
            path.rename(work / f"checkout-{attempt}.log")
    parts = re.split(r"(?m)^ \*{6} PrimeSim HSPICE --", log)[1:]
    if len(parts) != len(tasks):
        raise ValueError(f"incomplete HSPICE session, inspect {work}")
    for (stem, _, _), part in zip(tasks, parts, strict=True):
        (work / f"{stem}.lis").write_text(part)


def read_bench(work, stem, test, temp):
    _, perf, _, sweep, _, _ = _dataset()
    text = (work / f"{stem}.sp").read_text()
    log = (work / f"{stem}.lis").read_text()
    if ("hspice job concluded" not in log or re.search(r"\*\*error\*\*|job aborted|it did converge to a gmindc", log, re.I)):
        raise ValueError(f"failed or unreliable HSPICE solve for {stem}")
    analysis = perf.analysis_for(test)
    fields = [m for m in re.findall(r"^\.measure \w+ (\w+) ", text, re.M) if m != "row_id"]
    raw = (work / f"{stem}.{perf.RAW[analysis].split('.')[-1]}").read_text()
    # Interactive HSPICE inserts a title between the options and column names.
    raw = re.sub(r"(?m)^\.TITLE .*\n", "", raw)
    got = sweep.measurements(raw, {1: {}}, fields, None if test in perf.NOMINAL else temp, perf.optional(text))
    if test == "opamp_step":
        # HSPICE may find a crossing after the input has reversed.
        for key, start, end in (("rise_s", 15e-6, 20e-6), ("fall_s", 20e-6, 25e-6)):
            if key in got[1]:
                match = re.search(rf"(?m)^ +{key}= *(\S+) +targ= +(\S+) +trig= +(\S+)", log)
                if not match:
                    raise ValueError(f"missing {key} endpoints")
                elapsed, target, trigger = map(float, match.groups())
                if (not math.isclose(elapsed, got[1][key], rel_tol=1e-8, abs_tol=1e-16)
                        or not math.isclose(target - trigger, elapsed, abs_tol=2e-15)):
                    raise ValueError(f"inconsistent {key} endpoints")
                if not start <= trigger < target <= end:
                    del got[1][key]
    return {k: got[1].get(k, np.nan) for k in fields}


def _run_range(work, c, core, revision, ngspice):
    """Use the same 21 rail-to-rail follower samples in ngspice for difficult Magic DC solves."""
    path = ANAKIM / "circuits/opamp/shared/tb_range.sp"
    header, sweep = path.read_text().split(".DATA candidates rid ")
    if ".dc Vs 0 1 0.05 SWEEP DATA=candidates" not in sweep:
        raise ValueError("unexpected DC range testbench")
    inputs = [families._behavior(s.replace("$top", "device"))
              for s in header.splitlines() if s and not s.startswith("*")]
    wrapper, _ = families._wrapper(c, rcnet.dc_network(core))
    for corner, temp in TEMPERATURES.items():
        widths = tuple(sorted({m.width for m in c.mos}))
        cfg, cards = spice.model_cards(c.pdk, corner, revision, widths)
        stem = corner + "_opamp_range"
        deck = [f"* {c.topology} {corner} follower range", f".temp {temp}", cards,
                f".param vd={cfg['nominal_vdd_v']} vb={c.sizes['vb']}",
                ".option reltol=1e-7 vntol=1e-10 abstol=1e-15 itl1=500 itl2=200",
                *wrapper, *inputs, ".control", "set numdgt=13", "set wr_singlescale",
                "save v(out) v(free)", "dc vs 0 1 .05", f"wrdata {stem}.dat v(out) v(free)",
                "quit", ".endc", ".end", ""]
        spice.run(work, stem, "\n".join(deck), ngspice)


def _read_range(path):
    sweep = np.loadtxt(path)
    if (sweep.shape != (21, 3) or not np.isfinite(sweep).all()
            or not np.allclose(sweep[:, 0], np.linspace(0, 1, 21), rtol=0, atol=1e-12)):
        raise ValueError("incomplete op-amp range sweep")
    return dict(v_neg=sweep[0, 2], v_pos=sweep[-1, 2],
                **{f"s{i}": value for i, value in enumerate(sweep[:, 1])})


def score(work, category, vd, tasks, *, ngspice_range=False):
    _, _, specs, _, transient, updates = _dataset()
    rows = {corner: dict(corner=corner, temperature_c=temp, vdd_v=vd,
                         functionality="unknown", errors={}) for corner, temp in TEMPERATURES.items()}
    for stem, corner, test in tasks:
        row = rows[corner]
        try:
            if ngspice_range and test == "opamp_range":
                values = _read_range(work / f"{stem}.dat")
            else:
                values = read_bench(work, stem, test, row["temperature_c"])
            if test.endswith("_functional"):
                row.update(transient.metrics(category, values, vd))
            else:
                data = updates.physical(test, pd.DataFrame([values]), vd, None).iloc[0]
                row.update(data.to_dict())
        except (OSError, ValueError, KeyError, IndexError) as exc:
            row["errors"][test] = str(exc)
    # Preserve measurements from other successful benches on a partially failed run.
    frame = pd.DataFrame(rows.values()).assign(design_id=work.name)
    for key in ("gain_db", "bw_hz", "high_v", "low_v", "after_v", "gm_s", "ref_v"):
        if key not in frame:
            frame[key] = np.nan
    if category == "ota" and frame.gm_s.isna().any():
        frame["functionality"] = np.where(frame.gm_s.isna(), "unknown",
                                         np.where(frame.gm_s >= 1e-6, "functional", "nonfunctional"))
        frame["gbw_hz"] = 10 ** (frame.gain_db / 20) * frame.bw_hz
    else:
        frame = updates.derive(category, frame)
    keys = ["corner", "temperature_c", "vdd_v", "functionality", "errors",
            *(rule.metric for rule in specs.limits()[category])]
    selected = frame.reindex(columns=keys)
    return assess(category, selected.astype(object).where(pd.notna(selected), None).to_dict("records"))


def extend_clamp(work, rows, sizes, hspice):
    """Look for OTA nulls and compression beyond the initial ±0.2 VDD sweep."""
    _, _, _, sweep, _, _ = _dataset()
    from anakim.performance import dc_range
    from anakim.simulation import range_check

    pending = [(row, metric) for row in rows for metric in ("offset_v", "p1db_v")
               if metric in row["missing"] and "ota_static" not in row["errors"]]
    if not pending:
        return rows
    template = (ANAKIM / "circuits/ota/shared/tb_clamp_range.sp").read_text().replace("$top", "device")

    def measure(stage, cases):
        directory = work / stage
        directory.mkdir()
        tasks = []
        for key, (corner, bench, params) in cases.items():
            # Keep the original extracted core, model section and supply.
            deck = (work / f"{corner}_ota_static.sp").read_text()
            head, _ = deck.split(".ends device\n")
            shutil.copyfile(work / f"{corner}.inc", directory / f"{corner}.inc")
            rendered = sweep.render_sweep(bench, {1: params})
            (directory / f"{key}.sp").write_text(head + ".ends device\n" + rendered)
            tasks.append((key, corner, "ota_dc"))
        execute(directory, tasks, hspice)
        return {key: read_bench(directory, key, test, TEMPERATURES[corner]) for key, corner, test in tasks}

    scans = measure("clamp", {r["corner"]: (r["corner"], template, sizes) for r, _ in pending})
    for parts in (20, 80):
        cases = {}
        for row, metric in pending:
            corner = row["corner"]
            lo = range_check.bracket(scans[corner], metric, True)
            if lo is None:
                continue
            for reverse in (False, True):
                key = f"{corner}_{metric}_{int(reverse)}"
                bench = range_check.focused(template, True, reverse, parts)
                cases[key] = corner, bench, dict(sizes, spanlo=abs(lo) / 1000)
        if not cases:
            break
        values = measure(f"grid{parts}", cases)
        retry = []
        for row, metric in pending:
            corner = row["corner"]
            lo = range_check.bracket(scans[corner], metric, True)
            if lo is None:
                continue
            samples = [values[f"{corner}_{metric}_{i}"] for i in (0, 1)]
            status, _, fine = dc_range.resolve(metric, lo, True, row["vdd_v"], scans[corner], samples, parts)
            if status == "recovered":
                row[metric] = fine
            elif status == "dc_grid_disagreement":
                retry.append((row, metric))
        pending = retry
    return assess("ota", rows)


def run(block, args, tech=None):
    record = json.loads((block / "result.json").read_text())
    if record["category"] not in CATEGORIES:
        raise ValueError("no full performance suite for this circuit family")
    if record["design_id"] is None:
        trial_design(record)
    if args.extractor == "channel_rc":
        record, c, gds = pex.verified_layout(block)
        revision = record["model_revision"]
        cfg, _ = spice.model_cards(c.pdk, "TT", revision, (), "hspice")
        core, probes, stats = channel_rc.extract(c, cfg, gds, record)
        stats.update(gds_sha256=record["gds_sha256"], model_revision=revision)
    else:
        c, _, core, probes, stats = postlayout.prepare(block, tech, args)
    work = args.out / c.pdk / c.topology
    work.mkdir(parents=True, exist_ok=True)
    vd, tasks = decks(work, c, core, probes, stats, rc=args.extractor in ("starrc", "quantus"),
                      dc_controls=args.dc_controls)
    ng_range = args.ngspice_range and c.category == "opamp" and args.extractor == "magic"
    if ng_range:
        _run_range(work, c, core, stats["model_revision"], tools.executable("ngspice"))
        stats["range_simulator"] = "ngspice"
    execute(work, [t for t in tasks if not (ng_range and t[2] == "opamp_range")], args.hspice)
    rows = score(work, c.category, vd, tasks, ngspice_range=ng_range)
    if c.category == "ota":
        rows = extend_clamp(work, rows, c.sizes, args.hspice)
    limits = sha256((ANAKIM / "configs/performance_limits.csv").read_bytes()).hexdigest()
    result = dict(pdk=c.pdk, topology=c.topology, category=c.category, extractor=args.extractor,
                  design_id=record["design_id"], sizes=record["sizes"], simulator="hspice",
                  dc_controls=args.dc_controls,
                  limits_sha256=limits, **stats, corners=rows, passed=all(r["passed"] for r in rows))
    (work / "performance.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    return result
