"""Session requirements and comparisons, independent of search heuristics."""

import math
import re

from . import interface

GEOMETRY = ("routing_length_nm", "area_um2", "width_nm", "height_nm")
BUDGET = dict(trials=128, physical=8, simulations=3, confirmations=1, media=32, seconds=3600)
DEFAULT_ORDER = [dict(metric=metric) for metric in GEOMETRY[:2]]


def fields(data, allowed, required=()):
    if not isinstance(data, dict):
        raise ValueError("expected an object")
    if extra := data.keys() - set(allowed):
        raise ValueError(f"unknown fields {sorted(extra)}")
    if missing := set(required) - data.keys():
        raise ValueError(f"missing fields {sorted(missing)}")


def number(value):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError("expected a finite number")
    return value


def metric_name(metric):
    if not isinstance(metric, str) or not re.fullmatch("[a-zA-Z][a-zA-Z_0-9]*", metric):
        raise ValueError("invalid metric name")
    return metric


def parse(request):
    budget = request.get("budget", {})
    fields(budget, BUDGET)
    budget = BUDGET | budget
    if any(type(n) is not int or n < 0 for n in budget.values()) or not budget["seconds"]:
        raise ValueError("use nonnegative integer budgets and a positive time limit")
    constraints = request.get("constraints", {})
    fields(constraints, ("max_area_growth", "max_area_um2", "max_width_nm", "max_height_nm",
                         "port_sides", "array_edits", "allow_lumped", "local_routing", *interface.FIELDS))
    constraints = dict(max_area_growth=.02, port_sides={}, array_edits=True, allow_lumped=False) | constraints
    for name, value in constraints.items():
        if name in interface.FIELDS:
            continue  # Validated against the selected tech, network and baseline.
        if name in ("array_edits", "allow_lumped", "local_routing"):
            if type(value) is not bool:
                raise ValueError(f"invalid {name}")
        elif name == "port_sides":
            if not isinstance(value, dict) or any(v not in ("west", "east") for v in value.values()):
                raise ValueError("port_sides must map port names to west or east")
        elif number(value) < 0 or (name.endswith("_nm") and type(value) is not int):
            raise ValueError(f"invalid {name}")
    order = request.get("objective", DEFAULT_ORDER)
    if not isinstance(order, list) or not order:
        raise ValueError("expected a nonempty objective list")
    objective = []
    for term in order:
        fields(term, ("metric", "goal", "tolerance", "target"), ("metric",))
        metric = metric_name(term["metric"])
        term = dict(goal="min", tolerance=0) | term
        if term["goal"] not in ("min", "max") or number(term["tolerance"]) < 0:
            raise ValueError("expected goal min or max and a nonnegative tolerance")
        if "target" in term:
            number(term["target"])
        if any(t["metric"] == metric for t in objective):
            raise ValueError("duplicate objective")
        objective.append(term)
    limits = request.get("limits", {})
    if not isinstance(limits, dict):
        raise ValueError("expected electrical limits by metric")
    for metric, limit in limits.items():
        if metric_name(metric) in GEOMETRY or not isinstance(limit, dict) or list(limit) not in (["min"], ["max"]):
            raise ValueError("specify one electrical minimum or maximum per metric")
        number(next(iter(limit.values())))
    corners = request.get("corners", ["TT", "SS", "FF"])
    if (not isinstance(corners, list) or not corners or any(x not in ("TT", "SS", "FF") for x in corners)
            or len(set(corners)) != len(corners)):
        raise ValueError("expected distinct TT, SS or FF corners")
    electrical = request.get("electrical", bool(limits or "corners" in request or
                                                any(t["metric"] not in GEOMETRY for t in objective)))
    if type(electrical) is not bool or not electrical and (limits or "corners" in request or
                                                         any(t["metric"] not in GEOMETRY for t in objective)):
        raise ValueError("electrical requirements need simulation")
    return dict(budget=budget, constraints=constraints, objective=objective, limits=limits,
                electrical=electrical, corners=corners)


def violations(manifest, metrics, recipe):
    limits = manifest["constraints"]
    errors = []
    cap = manifest["compact_area_um2"] * (1 + limits["max_area_growth"])
    for metric in ("area_um2", "width_nm", "height_nm"):
        limit = limits.get("max_" + metric, math.inf)
        if metric == "area_um2":
            limit = min(limit, cap)
        if metrics[metric] > limit:
            errors.append(dict(rule="max_" + metric, expected=limit, actual=metrics[metric]))
    for net, side in limits["port_sides"].items():
        if recipe.get("port_sides", {}).get(net) != side:
            errors.append(dict(rule="port_side", target=net, expected=side,
                               actual=recipe.get("port_sides", {}).get(net)))
    return errors


def scores(candidate, manifest, *, refined=False):
    """Worst case is determined by the declared preference, even without a spec."""
    result = dict(candidate["metrics"])
    sim = candidate.get("refinement" if refined else "simulation", {})
    measurements = sim.get("measurements", {})
    for term in manifest["objective"]:
        name = term["metric"]
        if name in GEOMETRY:
            continue
        values = [measurements.get(k, {}).get("post_" + name) for k in manifest["corners"]]
        if all(type(v) in (int, float) and math.isfinite(v) for v in values):
            result[name] = (max if term["goal"] == "min" else min)(values)
        elif name in sim.get("worst", {}):
            value = sim["worst"][name]
            if type(value) in (int, float) and math.isfinite(value):
                result[name] = value
    return result


def qualified(candidate, manifest, *, refined=False):
    if candidate["physical"]["status"] != "pass" or candidate["violations"]:
        return False
    if "locks" in manifest and candidate["physical"].get("interface_violations") != []:
        return False
    if manifest["electrical"]:
        sim = candidate.get("refinement" if refined else "simulation", {})
        inputs = manifest["pins"]["electrical"]
        if (not inputs.get("supported") or sim.get("inputs") != inputs or sim.get("status") != "pass" or sim.get("stage") != "simulation"
                or sim.get("gds_sha256") != candidate["gds_sha256"]
                or sim.get("design_id") != manifest["design"]["design_id"]
                or set(sim.get("measurements", {})) != set(manifest["corners"])
                or sim["extraction"]["lumped_nets"] and not manifest["constraints"]["allow_lumped"]):
            return False
        for corner, row in sim["measurements"].items():
            if (row.get("condition_id") != inputs["condition_ids"][corner] or row.get("reproduced") is not True
                    or row.get("pre_functionality") != "functional" or row.get("post_functionality") != "functional"):
                return False
            for name in manifest["limits"]:
                margin = sim["margins"].get(corner, {}).get(name)
                if type(margin) not in (int, float) or not math.isfinite(margin) or margin < 0:
                    return False
    values = scores(candidate, manifest, refined=refined)
    return all(t["metric"] in values for t in manifest["objective"])


def comparable(a, b, manifest, *, refined=False):
    if not manifest["electrical"]:
        return True
    x, y = (c.get("refinement" if refined else "simulation", {}) for c in (a, b))
    if x.get("extraction", {}).get("lumped_nets") != y.get("extraction", {}).get("lumped_nets"):
        return False
    for name in manifest["corners"]:
        left, right = [s.get("measurements", {}).get(name) for s in (x, y)]
        if not left or not right or any(left.get(k) != right.get(k)
                                        for k in ("condition_id", "refined", "seeded_dc")):
            return False
    return True


def compare(a, b, manifest, *, refined=False):
    """Return -1 for a strict lexicographic improvement, 0 for an engineering tie."""
    x, y = (scores(c, manifest, refined=refined) for c in (a, b))
    for term in manifest["objective"]:
        metric = term["metric"]
        diff = x[metric] - y[metric]
        if abs(diff) > term["tolerance"]:
            return -1 if (diff < 0) == (term["goal"] == "min") else 1
    return 0


def target_met(candidate, manifest):
    if not candidate or not qualified(candidate, manifest):
        return False
    terms = [t for t in manifest["objective"] if "target" in t]
    values = scores(candidate, manifest)
    return bool(terms) and all((values[t["metric"]] - t["target"]) * (1 if t["goal"] == "min" else -1)
                               <= t["tolerance"] for t in terms)
