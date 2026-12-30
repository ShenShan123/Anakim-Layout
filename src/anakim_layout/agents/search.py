"""Auditable search over the same named actions available to an interactive agent."""

from collections import Counter, defaultdict
from itertools import zip_longest
import random
import time

from . import evidence, jobs, policy
from .store import digest, remaining


def _interleave(menu):
    groups = defaultdict(list)
    for action in menu:
        groups[action["action"]].append(action)
    priority = ("route_local", "shift_upper", "swap_groups", "swap_stages", "set_mim_bottom", "set_bank",
                "reinforce_supplies",
                "widen_trunk", "set_passive_variant", "set_port_side")
    return [a for row in zip_longest(*(groups[k] for k in priority)) for a in row if a]


def order(menu, method, seed, guide):
    """An agent supplies actual choices, never a callback or executable program."""
    if type(seed) is not int:
        raise ValueError("expected integer seed")
    if method == "guided":
        policy.fields(guide, ("hypothesis", "actions", "view"), ("hypothesis", "actions"))
        ranked = guide["actions"]
        if not isinstance(guide["hypothesis"], str) or not guide["hypothesis"].strip():
            raise ValueError("supply an agent hypothesis")
        if not isinstance(ranked, list) or not ranked or len(ranked) > 128:
            raise ValueError("supply 1 to 128 ranked agent choices")
        allowed = {digest(a) for a in menu}
        chosen = {digest(a) for a in ranked}
        if len(chosen) != len(ranked) or not chosen <= allowed:
            raise ValueError("duplicate or stale agent choice")
        return ranked + [a for a in _interleave(menu) if digest(a) not in chosen]
    if guide is not None:
        raise ValueError("guide is only valid for guided search")
    if method == "random":
        shuffled = menu[:]
        random.Random(seed).shuffle(shuffled)
        return shuffled
    if method == "local":
        return _interleave(menu)
    raise ValueError("expected local, random or guided search")


def _proxy(row, manifest):
    metrics = row["metrics"]
    return (*(metrics[t["metric"]] * (1 if t["goal"] == "min" else -1)
              for t in manifest["objective"] if t["metric"] in policy.GEOMETRY),
            metrics["routing_length_nm"], metrics["area_um2"])


def _shortlist(rows, manifest, method, guide):
    eligible = [r for r in rows if r["status"] == "routed" and not r["violations"]]
    if method == "guided" and manifest["objective"][0]["metric"] not in policy.GEOMETRY:
        preferred = {digest(a) for a in guide["actions"]}
        first = [r for r in eligible if digest(r["action"]) in preferred]
        eligible = [r for r in eligible if digest(r["action"]) not in preferred]
    else:
        first = []
    ranked = first + sorted(eligible, key=lambda r: _proxy(r, manifest))
    if manifest["electrical"] and len(ranked) > 2:
        # Test a different electrical hypothesis before another nearby offset.
        for i, other in enumerate(ranked[1:], 1):
            if other["action"]["action"] != ranked[0]["action"]["action"]:
                ranked.insert(1, ranked.pop(i))
                break
    return ranked


def frontiers(state, manifest):
    """Group Pareto sets by evidence stage and solver settings."""
    families = defaultdict(list)
    for key, c in state["candidates"].items():
        if c["violations"] or c["physical"]["status"] not in ("pending", "pass"):
            continue
        stage = "routed" if c["physical"]["status"] == "pending" else "physical"
        values = [c["metrics"][k] for k in ("area_um2", "routing_length_nm")]
        if manifest["electrical"] and policy.qualified(c, manifest):
            sim = c["simulation"]
            conditions = [(r["condition_id"], r.get("refined", False), r.get("seeded_dc", False))
                          for r in sim["measurements"].values()]
            stage = "simulation/" + digest([sorted(conditions), sim["extraction"]["lumped_nets"]])[:12]
            score = policy.scores(c, manifest)
            values.extend(score[t["metric"]] * (1 if t["goal"] == "min" else -1) for t in manifest["objective"])
        families[stage].append((key, values))

    def dominates(other, point):
        return other != point and all(x <= y for x, y in zip(other, point, strict=True))

    return {level: [key for key, p in group if not any(dominates(other, p) for _, other in group)]
            for level, group in families.items()}


def _limit(count, default):
    if count is None:
        return default
    if type(count) is not int or count < 0 or count > default:
        raise ValueError(f"expected an integer up to remaining budget {default}")
    return count


def search(session, *, method="local", seed=0, parent=None, guide=None, trials=None, checks=None,
           simulations=None, promote=True):
    start = time.monotonic()
    state, manifest = session.store.state(), session.manifest
    available = remaining(manifest, state)
    trials = _limit(trials, available["trials"])
    checks = _limit(checks, available["physical"])
    simulations = _limit(simulations, available["simulations"] if manifest["electrical"] else 0)
    if type(promote) is not bool:
        raise ValueError("expected a boolean promotion setting")
    if parent is None:
        parent = state["baselines"][manifest["constraints"].get("lock_baseline", "short")]
    c = jobs.candidate(state, parent)
    plan, _, _ = evidence.load(session.root, manifest, c)
    menu = session.menu(plan["placement"])
    sequence = order(menu, method, seed, guide)
    hypothesis = guide["hypothesis"] if guide else f"{method} neighborhood, seed {seed}"
    view = guide.get("view") if guide else None
    log = dict(op="search", parent=parent, method=method, seed=seed, menu_sha256=digest(menu),
               hypothesis=hypothesis, trials=trials, checks=checks, simulations=simulations)
    session.store.append(log)
    results, checks_run, simulated = [], [], 0
    incumbent = best = state["best"]
    reason = None
    current = parent
    while True:
        state = session.store.state()
        left = remaining(manifest, state)
        if policy.target_met(state["candidates"].get(best), manifest):
            reason = "target_met"
            break
        if not left["seconds"]:
            reason = "time_limit"
            break
        count = min(trials - (available["trials"] - left["trials"]), 128, len(sequence))
        if not count or checks == len(checks_run):
            reason = "actions_exhausted" if not sequence else "budget"
            break
        # For a large local budget leave room to branch from a verified improvement.
        if method == "local" and checks - len(checks_run) > 1:
            count = min(count, max(8, (trials + checks - 1) // checks))
        proposal = session.propose(current, sequence[:count], hypothesis=hypothesis, view=view)
        sequence = sequence[count:]
        rows = proposal["trials"]
        results.extend(rows)
        improved = False
        for item in _shortlist(rows, manifest, method, guide):
            if len(checks_run) >= checks or time.time() >= manifest["deadline"]:
                break
            key = item["candidate"]
            simulate = simulated < simulations
            outcome = session.evaluate(key, stage="simulation" if simulate else "physical")
            simulated += int(simulate)
            checks_run.append({k: outcome[k] for k in ("candidate", "job", "stage", "status") if k in outcome})
            state = session.store.state()
            c = state["candidates"][key]
            if not policy.qualified(c, manifest):
                continue
            prior = state["candidates"].get(best)
            if not prior or policy.comparable(c, prior, manifest) and policy.compare(c, prior, manifest) < 0:
                best, improved = key, True
                if policy.target_met(c, manifest):
                    break
            if method == "local" and checks > 2 and len(checks_run) % 2 == 0:
                break
        if policy.target_met(state["candidates"].get(best), manifest):
            reason = "target_met"
            break
        if improved and method == "local" and len(checks_run) < checks:
            current = best
            spec = evidence.load(session.root, manifest, state["candidates"][current])[0]["placement"]
            sequence = _interleave(session.menu(spec))
        elif not sequence:
            reason = "actions_exhausted"
            break

    confirmation = None
    state = session.store.state()
    left = remaining(manifest, state)
    if promote and best and best != incumbent and left["confirmations"] and left["seconds"]:
        response = session.request(dict(op="promote", candidate=best, incumbent=incumbent))
        confirmation = {k: response[k] for k in ("candidate", "job", "status", "promoted", "error") if k in response}
    state = session.store.state()
    costs = {k: available[k] - remaining(manifest, state)[k] for k in available}
    costs["seconds"] = time.monotonic() - start
    winner = state["candidates"].get(state["best"])
    records = dict(stop=reason, costs=costs, finalist=best, incumbent=incumbent, confirmation=confirmation,
                   counts=dict(Counter(r.get("duplicate", r["status"]) for r in results)),
                   checks_run=checks_run)
    session.store.append(dict(op="search_result", **records))
    report = dict(status="ok" if winner else "unmet", method=method, seed=seed, parent=parent,
                  menu_sha256=log["menu_sha256"], trials=results, frontiers=frontiers(state, manifest), **records)
    if winner:
        plan, _, _ = evidence.load(session.root, manifest, winner)
        report.update(recipe=plan["placement"], metrics=policy.scores(winner, manifest),
                      gds=winner["physical"]["directory"] + "/" + manifest["design"]["topology"] + ".gds")
    return report
