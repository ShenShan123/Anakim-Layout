"""Split the archived comparisons by topology and independently rebuild the test baselines."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from time import monotonic

from anakim_layout import build, circuit, placement, plans
from anakim_layout.agents.electrical import environment, evaluate
from anakim_layout.tech import TECHS
from anakim_layout.verification import controls, klayout, postlayout

DOCS = Path(__file__).resolve().parents[1] / "docs"
KEY = ("pdk", "topology", "design_id", "gds_sha256")
CORNERS = postlayout.CORNERS


def _read(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def _key(row):
    return tuple(row[field] for field in KEY)


def cohort(docs=DOCS):
    """Never use a representative's other PDKs as held-out test examples."""
    # Keep the original four-process development split and the design IDs
    # used for the historical simulations when the release adds new sizes.
    release = [r for r in _read(docs / "release/index.csv") if r["pdk"] != "icsprout55"]
    release += _read(docs / "release/previous.csv")
    index = {_key(r): r for r in release}
    if len(index) != len(release):
        raise ValueError("ambiguous release index")
    dev = {r["topology"] for r in release if r["representative"] == "True"}
    archive = docs / "postlayout"
    groups = defaultdict(dict)
    for row in _read(archive / "results.csv") + _read(archive / "families/results.csv"):
        key, corner = _key(row), row["corner"]
        if key not in index or corner in groups[key] or index[key]["passed"] != "True":
            raise ValueError(f"unmatched, unverified or duplicate archived comparison {key} {corner}")
        groups[key][corner] = row
    cases = []
    eligible = 0
    for key, rows in sorted(groups.items()):
        if set(rows) != set(CORNERS) or not all(
            r["reproduced"] == "True" and r["pre_functionality"] == "functional"
            and not r.get("lumped_nets") for r in rows.values()
        ):
            continue
        eligible += 1
        release_row = index[key]
        pdk, top, _, _ = key
        if placement.uses_array(circuit.Circuit(top, release_row["category"], pdk, {})):
            continue
        cases.append(dict(**{field: release_row[field] for field in (*KEY, "category", "fingers")},
                          split="development" if top in dev else "test",
                          conditions={c: rows[c]["condition_id"] for c in CORNERS},
                          lost=[c for c in CORNERS if rows[c]["post_functionality"] != "functional"]))
    test = [case for case in cases if case["split"] == "test"]
    summary = dict(archived=len(groups), eligible=eligible, general=len(cases), development=len(cases)-len(test),
                   test=len(test), topologies=len({c["topology"] for c in test}),
                   pdks=dict(Counter(c["pdk"] for c in test)), lost=sum(bool(c["lost"]) for c in test),
                   lost_corners=sum(len(c["lost"]) for c in test))
    return summary, cases


def _inputs(group):
    # Read each release table once for sizing and once for conditions.
    wanted = {c["design_id"] for c in group}
    designs = [d for d in circuit.released(group[0]["category"], {c["topology"] for c in group},
                                           {c["pdk"] for c in group}) if d.design_id in wanted]
    if len(designs) != len(wanted):
        raise ValueError("missing historical design")
    conditions = postlayout.conditions([asdict(d) for d in designs], CORNERS)
    return {d.design_id: (d, [conditions[d.design_id, corner] for corner in CORNERS]) for d in designs}


def _baseline(out, case, design, rows, short_wires):
    """Fresh standalone readback, DRC, LVS and paired simulation for each layout."""
    start = monotonic()
    if (design.pdk, design.topology) != (case["pdk"], case["topology"]):
        raise ValueError("historical design identity changed")
    physical = build.build(design, out, short_wires=short_wires)
    electrical = []
    errors = {}
    if physical["passed"]:
        try:
            tech, args = environment(design.pdk, out / "sim", CORNERS)
            block = postlayout.prepare((out / physical["report"]).parent, tech, args)
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
            return physical, [], {"extraction": str(error)}, round(monotonic() - start, 3)
        for row in rows:
            try:
                electrical.append(postlayout.run_corner(block, row, args))
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
                errors[row["corner"]] = str(error)
    return physical, electrical, errors, round(monotonic() - start, 3)


def _drift(row, original):
    """Compare IDs, extraction, solver choices, classification and every numeric pre/post metric."""
    changes = {}
    for key, old in original.items():
        if key in ("condition_id", "model_revision", "refined", "seeded_dc", "reproduced", "gds_sha256",
                   "magic_nets", "distributed_nets", "wire_r", "wire_c", "lumped_nets", "lost_function") or (
                       key.startswith(("pre_", "post_"))):
            new = row.get(key)
            if old == ("" if new is None else str(new)):
                continue
            if type(new) in (float, int) and old and float(old) == new:
                continue
            changes[key] = [old, new]
    return changes


def rebuild(cases, out, jobs, *, short_wires=False):
    start = monotonic()
    groups = defaultdict(list)
    for case in cases:
        groups[case["category"]].append(case)
    history = DOCS / "postlayout"
    archive = {(_key(row), row["corner"]): row for cat in groups for row in
               _read(history / ("results.csv" if cat == "ota" else f"families/{cat}.csv"))}
    pdks = sorted({c["pdk"] for c in cases})
    tools = {}
    for pdk in pdks:
        tech, args = environment(pdk, out / "sim", CORNERS)
        tools[pdk] = dict(technology=tech.name, magic=subprocess.check_output([args.magic, "--version"], text=True).strip(),
                          ngspice=subprocess.check_output([args.ngspice, "--version"], text=True).strip())
    tree = {c["topology"]: c["category"] for c in cases}
    sources = circuit.source_hashes(tree, set(tree))
    index, measurements, errors, drift = [], [], {}, {}
    with ProcessPoolExecutor(jobs) as pool:
        checks = {p: pool.submit(controls.check, TECHS[p]) for p in pdks}
        selections = [pool.submit(_inputs, group) for group in groups.values()]
        negative = {p: task.result() for p, task in checks.items()}
        inputs = {k: v for task in selections for k, v in task.result().items()}
        tasks = {pool.submit(_baseline, out, case, *inputs[case["design_id"]], short_wires): case for case in
                 sorted(cases, key=lambda c: -int(c["fingers"]))}
        for i, task in enumerate(as_completed(tasks), 1):
            case = tasks[task]
            label = f"{case['pdk']}/{case['topology']}"
            try:
                result, rows, failures, seconds = task.result()
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
                errors[label] = str(error)
                print(f"{i}/{len(cases)} {label} {error}", flush=True)
                continue
            index.append(dict(**result, seconds=seconds))
            if failures:
                errors[label] = failures
            if not short_wires and result["gds_sha256"] != case["gds_sha256"]:
                drift[label] = {"gds_sha256": [case["gds_sha256"], result["gds_sha256"]]}
            for row in rows:
                old = archive[_key(case), row["corner"]]
                if short_wires:
                    # Geometry and extracted outcomes can change by design. Hold
                    # the schematic, conditions and solver policy fixed.
                    old = {k: v for k, v in old.items() if k.startswith("pre_")
                           or k in ("condition_id", "model_revision", "refined", "seeded_dc", "reproduced")}
                if diff := _drift(row, old):
                    drift[f"{label}/{row['corner']}"] = diff
            measurements.extend(rows)
            print(f"{i}/{len(cases)} {label} {result['passed']=} {len(rows)} pairs, "
                  f"{sum(r['lost_function'] for r in rows)} lost, {seconds}s", flush=True)
    postlayout._csv(out / "index.csv", sorted(index, key=_key))
    postlayout._csv(out / "results.csv", sorted(measurements, key=lambda r: (_key(r), r["corner"])))
    (out / "drift.json").write_text(json.dumps(drift, indent=2, sort_keys=True) + "\n")
    passed = sum(r["passed"] for r in index)
    changed = circuit.changed_sources(tree, sources)
    clean = passed == len(cases) and not changed
    summary = dict(layouts=len(cases), passed=passed, clean=clean, comparisons=len(measurements),
                   short_wires=short_wires,
                   schematic_reproduced=sum(r["reproduced"] for r in measurements),
                   lost_layouts=len({r["design_id"] for r in measurements if r["lost_function"]}),
                   lost_corners=sum(r["lost_function"] for r in measurements),
                   drift_records=len(drift), errors=errors, changed_sources=changed,
                   elapsed_s=round(monotonic() - start, 3), tools=tools,
                   klayout=subprocess.check_output([klayout.KLAYOUT, "-v"], text=True).strip(),
                   decks={p: klayout.deck_info(TECHS[p]) for p in pdks}, negative_controls=negative)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if not isinstance(v, dict)}, indent=2))
    return clean and not errors and len(measurements) == 3 * len(cases) and not drift


def margins(kind, row):
    """Signed distances to the release thresholds, in V except for gm and pump current.

    Express gains in output volts at the applied stimulus, and codes in
    output volts at the released LSB size. Never compare different families.
    Classification always comes directly from the original release scorer.
    """
    v = float(row["vdd_v"])
    x = {k[5:]: float(y) for k, y in row.items() if k.startswith("post_")
         and k != "post_functionality" and y not in (None, "")}
    if kind == "ota":
        return {"gm_s": x["gm_s"] - 1e-6}
    if kind == "chargepump":
        return {k: x[k] - 1e-9 for k in ("source_current_a", "sink_current_a")}
    if kind in ("adc", "dac"):
        return dict(error_v=(.5-x["max_error_lsb"]) * v/8, step_v=x["min_step_lsb"] * v/8,
                    mid_v=x["mid_v"] - .5*v)
    if kind == "opamp":
        return dict(step_v=(.3-abs(x["step_gain"]-1)) * .1*v, before_v=.05*v-abs(x["before_v"]-.6*v),
                    tracking_v=.05*v-abs(x["tracking_error_v"]), span_v=.02*v-(x["high_v"]-x["low_v"]))
    if kind == "ldo":
        return dict(before_v=.05*v-abs(x["before_v"]-.7*v), after_v=.05*v-abs(x["after_v"]-.7*v),
                    span_v=.03*v-(x["high_v"]-x["low_v"]))
    if kind == "bandgap":
        return dict(ref_v=min(x["ref_v"]-.1, .95*v-x["ref_v"]), delta_v=x["delta_vbe_v"]-.01,
                    span_v=.001-(x["high_v"]-x["low_v"]))
    if kind == "converter":
        # The independent positive power requirement is checked by the scorer.
        return dict(ratio_v=min(x["ratio"]-.4, .52-x["ratio"])*v,
                    ripple_v=min(x["ripple_v"], .1*v-x["ripple_v"]),
                    settling_v=.02*v-abs(x["settling_shift_v"]))
    if kind == "filter":
        stimulus = .05*v / 2**.5
        return dict(pass_v=min(x["pass_gain"]-.7, 1.5-x["pass_gain"])*stimulus,
                    stop_v=(.25-x["stop_gain"])*stimulus, band_v=x["band_v"])
    if kind in ("sensor", "differential"):
        lo, hi = ("before_v", "after_v") if kind == "sensor" else ("neg_v", "pos_v")
        levels = dict(lo_v=x[lo]-.02*v, hi_v=.98*v-x[hi], order_v=x[hi]-x[lo],
                      step_v=(x["step_gain"]-1)*.02*v)
        if kind == "sensor":
            return levels | dict(bridge_v=x["bridge_v"], preamp_v=x["preamp_v"])
        return levels | dict(stage_v=x["stage_v"], before_v=-x["before_v"], after_v=x["after_v"])
    if kind == "sampler":
        return dict(hold_v=.05*v-x["hold_error_v"], acquisition_v=.05*v-abs(x["acquisition_error_v"]),
                    droop_v=.02*v-abs(x["droop_v"]))
    if kind == "mux":
        return dict(error_v=.08*v-x["max_error_v"], branch_v=x["branch_v"]-.5*v)
    if kind == "comparator":
        return dict(decision_v=x["decision_margin_v"]-.2*v, reset_v=.05*v-x["reset_error_v"])
    if kind == "delay":
        return dict(high_v=x["high_v"]-.9*v, low_v=.1*v-x["low_v"], internal_v=.1*v-x["internal_v"])
    raise ValueError(f"no margin report for {kind}")


def _measured(root, case, entry, short):
    block = json.loads((root / entry["report"]).read_text())
    pdk, top, design, gds = _key(block)
    if (_key(entry) != _key(block) or _key(case)[:3] != (pdk, top, design)
            or block["short_wires"] is not short or not block["passed"] or not block["drc"]["clean"]
            or not block["lvs"]["clean"] or sha256((root / entry["gds"]).read_bytes()).hexdigest() != gds):
        raise ValueError(f"invalid physical results for {entry['report']}")
    lost, modes, distances = [], {}, []
    for corner in CORNERS:
        row = json.loads((root / "sim" / pdk / top / corner / "result.json").read_text())
        if (_key(row) != _key(block) or row["condition_id"] != case["conditions"][corner]
                or row["corner"] != corner or not row["reproduced"] or row["pre_functionality"] != "functional"):
            raise ValueError(f"invalid comparison at {pdk}/{top}/{corner}")
        if row["lost_function"]:
            lost.append(corner)
        modes[corner] = tuple(row.get(k) for k in ("model_revision", "lumped_nets", "refined", "seeded_dc"))
        distances.extend((value, name, corner) for name, value in margins(case["category"], row).items())
    margin, rule, corner = min(distances)
    return dict(gds_sha256=gds, lost=" ".join(lost), area_um2=block["area_um2"],
                wire_nm=block["routing_length_nm"], worst_corner=corner, rule=rule, margin=margin,
                seconds=entry["seconds"]), modes


def _confirm(row, method, root, out):
    """Independently replay a changed classification with a smaller maximum timestep."""
    pdk, kind, name = row["pdk"], row["category"], row["topology"]
    directory = out / "confirmation" / method / pdk / name
    saved = plans.read(root / pdk / kind / name / "plan.json")
    d, = build.select(kind, {name}, {pdk}, row["design_id"])
    physical = build.build(d, directory, replay=saved)
    if not physical["passed"] or physical["gds_sha256"] != row[method + "_gds_sha256"]:
        raise ValueError(f"physical replay failed for {pdk}/{name}")
    checked = evaluate((directory / physical["report"]).parent, directory / "sim", corners=CORNERS, refine=True)
    if (checked["status"] not in ("pass", "failed") or checked["extraction"]["lumped_nets"]
            or any(not r["reproduced"] or not r.get("refined") or r["pre_functionality"] != "functional"
                   for r in checked["measurements"].values())):
        raise ValueError(f"incomplete refined simulation for {pdk}/{name}")
    rows = []
    for corner, result in checked["measurements"].items():
        rule, value = min(margins(kind, result).items(), key=lambda item: item[1])
        step, = {t["max_step_s"] for t in checked["traces"] if t["corner"] == corner}
        rows.append(dict(pdk=pdk, topology=name, method=method, gds_sha256=result["gds_sha256"], corner=corner,
                         condition_id=result["condition_id"], max_step_s=step, rule=rule, margin=value,
                         lost_function=result["lost_function"],
                         stable=result["lost_function"] == (corner in row[method + "_lost"].split())))
    return rows


def compare(cases, compact, short, out, *, confirm=False, jobs=1):
    """Make a paired ledger from the two runs, including ties and drift."""
    roots = compact, short
    reports = [json.loads((root / "summary.json").read_text()) for root in roots]
    for report in reports:
        if (not report["clean"] or report["errors"] or report["passed"] != len(cases)
                or report["schematic_reproduced"] != len(cases)*3):
            raise ValueError("incomplete physical or paired simulation evidence")
    if any(reports[0][k] != reports[1][k] for k in ("tools", "decks", "klayout")):
        raise ValueError("incomparable tools or decks")
    indexes = [{r["design_id"]: r for r in _read(root / "index.csv")} for root in roots]
    drift = json.loads((compact / "drift.json").read_text())
    rows = []
    for case in cases:
        (a, first), (b, second) = [_measured(root, case, idx[case["design_id"]], root == short)
                                  for root, idx in zip(roots, indexes)]
        label = f"{case['pdk']}/{case['topology']}"
        changed = [c for c in CORNERS if first[c] != second[c]]
        result = {k: case[k] for k in ("pdk", "category", "topology", "design_id", "fingers")}
        result.update(historical_lost=" ".join(case["lost"]),
                      drift=any(k == label or k.startswith(label + "/") for k in drift),
                      incomparable=" ".join(changed))
        result.update({"compact_" + k: v for k, v in a.items()})
        result.update({"short_" + k: v for k, v in b.items()})
        outcome = {(False, False): "retained", (False, True): "regressed",
                   (True, False): "recovered", (True, True): "still_failing"}
        rows.append(dict(**result, delta_area_um2=round(b["area_um2"]-a["area_um2"], 6),
                         delta_wire_nm=b["wire_nm"]-a["wire_nm"],
                         delta_margin="" if changed else b["margin"]-a["margin"],
                         outcome="incomparable" if changed else outcome[bool(a["lost"]), bool(b["lost"])]))
    postlayout._csv(out / "cohort.csv", rows)
    summary = dict(layouts=len(rows), outcomes=dict(Counter(r["outcome"] for r in rows)),
                   drift=sum(r["drift"] for r in rows),
                   unchanged_gds=sum(r["compact_gds_sha256"] == r["short_gds_sha256"] for r in rows))
    if confirm:
        with ProcessPoolExecutor(jobs) as pool:
            tasks = [pool.submit(_confirm, row, method, root, out)
                     for row in rows if row["compact_lost"] != row["short_lost"] and not row["incomparable"]
                     for method, root in zip(("compact", "short"), roots)]
            refined = [r for task in tasks for r in task.result()]
        postlayout._csv(out / "refined.csv", refined)
        summary.update(refined_pairs=len(refined), unstable=sum(not r["stable"] for r in refined))
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="fresh destination for cohort and evaluation data")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--rebuild", action="store_true", help="verify and simulate all held-out layouts")
    action.add_argument("--compare", type=Path, nargs=2, metavar=("COMPACT", "SHORT"),
                        help="compare two independent rebuilds")
    parser.add_argument("--confirm-changes", action="store_true",
                        help="replay both layouts at finer steps when any corner changes function")
    parser.add_argument("--short-wires", action="store_true", help="rebuild with wire refinement at the same IDs")
    parser.add_argument("--jobs", type=int, default=6)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("expected --jobs >= 1")
    if args.short_wires and not args.rebuild:
        parser.error("--short-wires requires --rebuild")
    if args.confirm_changes and not args.compare:
        parser.error("--confirm-changes requires --compare")
    summary, cases = cohort()
    print(json.dumps(summary, indent=2), flush=True)
    args.out.mkdir(parents=True)
    (args.out / "cohort.json").write_text(json.dumps(dict(summary=summary, cases=cases), indent=2) + "\n")
    test = [c for c in cases if c["split"] == "test"]
    if args.compare:
        compare(test, *args.compare, args.out, confirm=args.confirm_changes, jobs=args.jobs)
    if args.rebuild and not rebuild(test, args.out, args.jobs, short_wires=args.short_wires):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
