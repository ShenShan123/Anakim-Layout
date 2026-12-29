"""Paired layout search with shared, verified starting points and independent budgets."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
from pathlib import Path
import shutil
import statistics
import time

from anakim_layout.agents import Session, evidence, policy
from anakim_layout.agents.store import digest, read, write

if __package__:
    from .agent_cohort import cohort, margins
else:
    from agent_cohort import cohort, margins


def key(case):
    return case["pdk"] + "-" + case["topology"]


def prepare(out, case, budget):
    """Physical and paired electrical evidence is common to all methods."""
    base = out / "bases" / key(case)
    s = Session(base)
    if not s.store.db.exists():
        s.start(case["topology"], case["pdk"], case["design_id"], budget=budget, electrical=True, views=[])
    state = s.store.state()
    if state["baselines"]["compact"] != case["gds_sha256"]:
        raise ValueError("baseline drift")
    for c in state["candidates"].values():
        if c["physical"]["status"] != "pass" or c["simulation"]["status"] not in ("pass", "failed"):
            raise ValueError(f"baseline checks incomplete for {base}")
        evidence.validate(base, s.manifest, c)
    parent = state["baselines"]["short"]
    info = s.inspect(parent, views=[])
    plan, _, _ = evidence.load(base, s.manifest, info["record"])
    menu = info["actions"]
    write(base / "menu.json", dict(parent=parent, actions=menu, groups=info["groups"], route=plan["routing"],
                                   metrics=info["record"]["metrics"], mim_bottom=plan["placement"]["mim_bottom"]))
    return key(case), len(menu)


def parallel(fn, tasks, jobs):
    failures = {}
    with ProcessPoolExecutor(jobs) as pool:
        pending = {pool.submit(fn, *args): args for args in tasks}
        for n, future in enumerate(as_completed(pending), 1):
            try:
                print(n, *future.result(), flush=True)
            except Exception as error:
                label = key(pending[future][1])
                failures[label] = repr(error)
                print(label, repr(error), flush=True)
    if failures:
        raise RuntimeError(failures)


def cases_for(args):
    _, cases = cohort()
    return sorted([c for c in cases if c["split"] == args.split and
                   (not args.topology or c["topology"] in args.topology)], key=lambda c: -int(c["fingers"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "run", "report"])
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--topology", nargs="+")
    parser.add_argument("--split", choices=["test", "development"], default="test")
    parser.add_argument("--seeds", type=int, nargs="+", default=[19, 73])
    parser.add_argument("--trials", type=int, default=8)
    parser.add_argument("--checks", type=int, default=1)
    parser.add_argument("--seconds", type=int, default=1800)
    parser.add_argument("--guide", type=Path)
    parser.add_argument("--methods", nargs="+", choices=("local", "random", "guided"), default=["local", "random", "guided"])
    parser.add_argument("--ready", action="store_true", help="process only completed baseline sessions")
    args = parser.parse_args()
    if len(set(args.seeds)) != len(args.seeds) or len(set(args.methods)) != len(args.methods):
        parser.error("use distinct seeds and methods")
    cases = cases_for(args)
    if not cases:
        parser.error("empty selection")
    if args.command == "prepare":
        budget = dict(trials=args.trials, physical=args.checks, simulations=args.checks,
                      seconds=args.seconds, confirmations=1, media=8)
        parallel(prepare, [(args.out, c, budget) for c in cases], args.jobs)
    else:
        campaign(args, cases)


def fork(base, out):
    """Start a fresh clock from exactly the same baseline evidence."""
    source = Session(base)
    state, manifest = source.store.state(), source.manifest
    if set(state["baselines"].values()) != set(state["candidates"]):
        raise ValueError("unexpected trials in shared baseline")
    for c in state["candidates"].values():
        evidence.validate(base, manifest, c)
    s = Session(out)
    if not s.store.db.exists():
        for name in ("candidates", "jobs"):
            shutil.copytree(base / name, out / name)
        now = time.time()
        manifest.update(started=now, deadline=now + manifest["budget"]["seconds"])
        s.store.initialize(manifest, state["candidates"], state["baselines"])
        with s.store.transaction(dict(op="common_baselines", manifest=state["manifest"])) as new:
            new.update(best=state["best"], fallback=state["fallback"])
    return s


def run(out, case, method, seed, decision):
    name = key(case)
    base = out / "bases" / name
    path = out / f"{method}-{seed}" / name
    if (path / "search.json").exists():
        return name, method, seed, "completed"
    menu = read(base / "menu.json")
    options = {}
    if method == "guided":
        if not decision:
            raise ValueError(f"missing recorded decisions for {name}")
        if decision["menu_sha256"] != digest(menu["actions"]):
            raise ValueError("guide was for a different action menu")
        nets = ", ".join(decision["signals"])
        options["guide"] = dict(hypothesis=f"Test local rerouting around {nets} against row offsets.",
                                actions=[menu["actions"][i] for i in decision["actions"]])
    s = fork(base, path)
    response = s.request(dict(op="search", method=method, seed=seed, parent=menu["parent"], **options))
    if response["status"] not in ("ok", "unmet"):
        raise RuntimeError(response)
    if response["menu_sha256"] != digest(menu["actions"]):
        raise ValueError("action menu changed")
    write(path / "search.json", response)
    return name, method, seed, response["status"], response["counts"], response["costs"]["seconds"]


def campaign(args, cases):
    guide_path = args.guide or Path(__file__).resolve().parents[1] / "docs/agents/guide.json"
    guide = read(guide_path)["decisions"] if "guided" in args.methods else {}
    if args.ready:
        cases = [c for c in cases if (args.out / "bases" / key(c) / "menu.json").exists()]
    if not cases:
        raise ValueError("no completed baselines")
    if args.command == "report":
        report(args, cases)
        return
    tasks = [(args.out, c, method, seed, guide.get(key(c))) for c in cases
             for seed in args.seeds for method in args.methods
             if not (args.out / f"{method}-{seed}" / key(c) / "search.json").exists()]
    parallel(run, tasks, args.jobs)


def _row(path, case, method, seed, source):
    result = read(path / "search.json")
    s = Session(path)
    state, manifest = s.store.state(), s.manifest
    common = source.store.state()
    if (result["menu_sha256"] != digest(read(source.root / "menu.json")["actions"])
            or result["parent"] != common["baselines"]["short"] or result["method"] != method
            or result["incumbent"] != common["best"] or result["best"] != state["best"]
            or any(manifest[k] != v for k, v in source.manifest.items() if k not in ("started", "deadline"))
            or manifest["design"]["design_id"] != case["design_id"] or result["seed"] != seed
            or any(value < 0 for value in result["remaining"].values())):
        raise ValueError(f"unpaired experiment at {path}")
    winner = state["candidates"][state["best"] or state["fallback"]]
    evidence.validate(path, manifest, winner)
    qualified = policy.qualified(winner, manifest)
    if qualified != bool(state["best"]):
        raise ValueError("inconsistent qualification")
    promoted = bool((result["confirmation"] or {}).get("promoted"))
    if promoted != (state["best"] != common["best"]):
        raise ValueError("winner changed without independent verification")
    attempts = [state["jobs"][c["job"]] for c in result["checks_run"]]
    passed, simulated, timeouts = 0, 0, 0
    observed = {}
    for attempt in attempts:
        job_dir = path / attempt["directory"]
        if not (job_dir / "outcome.json").exists():
            timeouts += int("time" in attempt.get("error", ""))
            continue
        outcome = read(job_dir / "outcome.json")
        if "physical" not in outcome:
            continue
        candidate = state["candidates"][attempt["candidate"]] | outcome
        evidence.validate(path, manifest, candidate)
        observed[candidate["id"]] = candidate
        passed += int(candidate["physical"]["status"] == "pass")
        simulated += int(candidate["simulation"]["status"] in ("pass", "failed"))
    false_acceptance = False
    if promoted:
        confirmation = state["jobs"][result["confirmation"]["job"]]
        replay = read(path / confirmation["directory"] / "outcome.json")
        candidate = observed[winner["id"]]
        false_acceptance = (
            confirmation["status"] != "pass" or not confirmation["confirm"]
            or any(replay.get(k) != winner[k] for k in ("physical", "simulation"))
            or not policy.qualified(candidate, manifest) or not policy.comparable(candidate, winner, manifest)
            or policy.compare(candidate, winner, manifest) != 0
            or candidate["physical"]["directory"] == winner["physical"]["directory"]
            or candidate["simulation"]["directory"] == winner["simulation"]["directory"])
    scores = winner["simulation"]["measurements"]
    margin, corner, rule = min((v, corner, rule) for corner, row in scores.items()
                               for rule, v in margins(case["category"], row).items())
    baseline = common["candidates"][common["best"] or common["fallback"]]
    counts = result["counts"]
    return dict(pdk=case["pdk"], topology=case["topology"], method=method, seed=seed, qualified=qualified,
                recovered=bool(case["lost"]) and qualified, regressed=not case["lost"] and not qualified,
                promoted=promoted, false_acceptance=false_acceptance, selected_sha256=winner["id"], area_um2=winner["metrics"]["area_um2"],
                wire_nm=winner["metrics"]["routing_length_nm"],
                delta_wire_nm=winner["metrics"]["routing_length_nm"]-baseline["metrics"]["routing_length_nm"],
                worst_corner=corner, rule=rule, margin=margin, attempts=len(attempts), physical_pass=passed,
                simulated=simulated, simulation_pass=sum(a["status"] == "pass" and a["stage"] == "simulation"
                                                        for a in attempts),
                inconclusive=sum(a["status"] == "inconclusive" for a in attempts),
                timeouts=timeouts, rejected=counts.get("rejected", 0), duplicates=counts.get("gds", 0)+counts.get("recipe", 0),
                routed=counts.get("routed", 0), seconds=round(result["costs"]["seconds"], 3), stop=result["stop"],
                confirmation=(result["confirmation"] or {}).get("status", ""))


def _paired(rows, methods):
    """One vote per topology, with mixed outcomes kept separate."""
    groups = defaultdict(dict)
    for r in rows:
        groups[r["topology"], r["pdk"], r["seed"]][r["method"]] = r
    if "local" not in methods:
        return {}
    out = {}
    for method in methods:
        if method == "local":
            continue
        by_name = defaultdict(set)
        totals = Counter()
        for (name, _, _), record in groups.items():
            def value(k):
                r = record[k]
                return (0, r["wire_nm"], r["area_um2"]) if r["qualified"] else (1, 0, 0)
            a, b = value(method), value("local")
            label = "win" if a < b else "loss" if a > b else "tie"
            totals[label] += 1
            outcomes = by_name[name]
            if label != "tie":
                outcomes.add(label)
        topology = Counter("mixed" if len(v) > 1 else next(iter(v), "tie") for v in by_name.values())
        out[method] = dict(cases=totals, topologies=topology)
    return out


def report(args, cases):
    """Re-read the original check and independent confirmation before counting wins."""
    rows = []
    for case in cases:
        source = Session(args.out / "bases" / key(case))
        for method in args.methods:
            for seed in args.seeds:
                path = args.out / f"{method}-{seed}" / key(case)
                rows.append(_row(path, case, method, seed, source))
    with (args.out / "results.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    summaries = {}
    for method in args.methods:
        group = [r for r in rows if r["method"] == method]
        counts = {k: sum(r[k] for r in group) for k in ("qualified", "recovered", "regressed", "promoted", "attempts",
                  "physical_pass", "simulated", "simulation_pass", "inconclusive", "timeouts", "rejected",
                  "duplicates", "routed")}
        seconds = sum(r["seconds"] for r in group)
        summaries[method] = dict(runs=len(group), **counts, seconds=round(seconds, 3),
                                 median_seconds=statistics.median(r["seconds"] for r in group),
                                 seconds_per_promotion=(round(seconds/counts["promoted"], 3)
                                                        if counts["promoted"] else None),
                                 inference_tokens=None, inference_cost=None,
                                 confirmation_failures=sum(r["confirmation"] in ("inconclusive", "failed") for r in group))
    summary = dict(cases=len(cases), seeds=args.seeds, methods=summaries,
                   false_acceptances=sum(r["false_acceptance"] for r in rows),
                   budget=source.manifest["budget"], versus_local=_paired(rows, args.methods))
    write(args.out / "summary.json", summary)
    print(summary)
    if summary["false_acceptances"]:
        raise RuntimeError("independent confirmation did not substantiate every acceptance")


if __name__ == "__main__":
    main()
