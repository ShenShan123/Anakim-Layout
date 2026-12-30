"""Bounded rectilinear routing on one metal layer, with fixed endpoints."""

from heapq import heappop, heappush
from itertools import pairwise

MAX_STEPS = 2048
MAX_BENDS = 12


def distance(a, b):
    return abs(b[0]-a[0]) + abs(b[1]-a[1])


def simplify(points):
    path = []
    for p in points:
        if path and path[-1] == p:
            continue
        if len(path) >= 2 and distance(path[-2], p) == distance(path[-2], path[-1]) + distance(path[-1], p):
            if path[-2][0] == p[0] or path[-2][1] == p[1]:
                path.pop()
        path.append(p)
    return path


def find(start, end, region, obstacles, pitch):
    """Obstacles are open rectangles already expanded by clearance and half wire width.

    Use only endpoint and obstacle-edge coordinates, so even a long unobstructed
    run costs a single step. The search never expands beyond the local window.
    """
    left, low, right, high = region
    x, y = start
    u, v = end
    left, right = max(left, min(x, u)-8*pitch), min(right, max(x, u)+8*pitch)
    low, high = max(low, min(y, v)-8*pitch), min(high, max(y, v)+8*pitch)
    if not (left <= min(x, u) <= max(x, u) <= right and low <= min(y, v) <= max(y, v) <= high):
        raise ValueError("endpoint outside the local routing window")
    boxes = [r for r in obstacles if r[0] < right and r[2] > left and r[1] < high and r[3] > low]

    def clear(a, b):
        i, j = a
        k, m = b
        x0, x1, y0, y1 = min(i, k), max(i, k), min(j, m), max(j, m)
        return not any(l < x1 and r > x0 and t > y0 and d < y1 for l, d, r, t in boxes)

    if not clear(start, start) or not clear(end, end):
        raise ValueError("blocked landing")
    if (x == u or y == v) and clear(start, end):
        return [start, end], "straight"
    for elbow in ((x, v), (u, y)):
        if clear(start, elbow) and clear(elbow, end):
            return [start, elbow, end], "L"

    xs, ys = {x, u}, {y, v}
    for l, d, r, t in boxes:
        xs.update(i for i in (l, r) if left <= i <= right)
        ys.update(j for j in (d, t) if low <= j <= high)
    if len(xs) + len(ys) > 512:
        raise ValueError("too many obstacle edges for local routing")
    choices = [[start, (i, y), (i, v), end] for i in sorted(xs)]
    choices += [[start, (x, j), (u, j), end] for j in sorted(ys)]
    for path in sorted(choices, key=lambda p: sum(distance(a, b) for a, b in pairwise(p))):
        if all(clear(a, b) for a, b in pairwise(path)):
            return simplify(path), "Z"

    # A* keeps incoming direction in its state to charge for corners. Manhattan
    # distance is a lower bound on the remaining length, before corner costs.
    axes = sorted(xs), sorted(ys)
    queue = [(distance(start, end), 0, start, -1)]
    cost = {(start, -1): 0}
    previous = {}
    for _ in range(MAX_STEPS):
        if not queue:
            break
        _, current, p, incoming = heappop(queue)
        state = p, incoming
        if current != cost[state]:
            continue
        if p == end:
            path = [p]
            while state in previous:
                state = previous[state]
                path.append(state[0])
            result = simplify(reversed(path))
            if len(result) > MAX_BENDS+2:
                raise ValueError("local route exceeds bend limit")
            return result, "A*"
        for axis, values in enumerate(axes):
            i = values.index(p[axis])
            for j in (i-1, i+1):
                if not 0 <= j < len(values):
                    continue
                q = (values[j], p[1]) if axis == 0 else (p[0], values[j])
                new = current + distance(p, q) + (pitch if incoming not in (-1, axis) else 0)
                if new < cost.get((q, axis), float("inf")) and clear(p, q):
                    cost[q, axis] = new
                    previous[q, axis] = state
                    heappush(queue, (new + distance(q, end), new, q, axis))
    raise ValueError("no path within local routing limits")
