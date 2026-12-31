"""Route facing rows using staggered met3 risers and shared met2 tracks."""

from collections import defaultdict
from dataclasses import dataclass, field
from itertools import pairwise

from anakim_layout.tech import Tech


@dataclass
class Channel:
    height: int
    tracks: int
    labels: dict
    trunks: dict  # net -> (left, right, centre, width)
    pins: dict
    length: int  # Total horizontal and vertical wire length, in nm
    detail: dict = field(default_factory=dict)  # Only nets changed by a local route

    def net_length(self, net):
        """Drawn channel length in nm, including only risers that need routing."""
        if net in self.detail:
            return self.detail[net]["length_nm"]
        left, right, y, _ = self.trunks[net]
        return right - left + sum((self.height - y if top else y) - py
                                  for top, _, py, _ in self.pins[net])

    def rectangles(self, net, tech):
        """Yield the actual channel masks in writer order, including local replacements."""
        left, right, y, width = self.trunks[net]
        h = tech.cut["via2"][0] // 2
        if net in self.detail:
            detail = self.detail[net]
            for layer, points in detail["paths_nm"]:
                for a, b in pairwise(points):
                    yield layer, segment(tech, layer, width, a, b)
            for pad in detail.get("pads_nm", ()):
                yield "met3", pad
            for x, cy in detail["cuts_nm"]:
                yield "via2", (x-h, cy-h, x+h, cy+h)
            return
        yield "met2", (left, y - width//2, right, y + width//2)
        for top, x, py, via in self.pins[net]:
            landing = self.height - py if top else py
            yield "met3", segment(tech, "met3", width, (x, y), (x, landing))
            for cy in ([y, landing] if via else [y]):
                yield "via2", (x-h, cy-h, x+h, cy+h)

    def draw(self, wires, tech: Tech):
        for net in self.trunks:
            for layer, box in self.rectangles(net, tech):
                wires.rect(tech.layers[layer], *box)


def segment(tech, layer, width, a, b):
    """A rectilinear segment with a landing at each end, in integer nm."""
    x, y = a
    u, v = b
    if (x != u and y != v) or layer not in ("met2", "met3"):
        raise ValueError("invalid channel segment")
    dx, dy = (tech.riser_end, width//2) if layer == "met2" else (tech.riser//2, tech.riser_end)
    return min(x, u)-dx, min(y, v)-dy, max(x, u)+dx, max(y, v)+dy


def _pack(spans, widths, space):
    """Left-edge interval packing. Reuse a compatible track of the same width first."""
    tracks = []
    for left, right, net in sorted(spans):
        width = widths[net]
        choice = None
        for i, (end, size, _) in enumerate(tracks):
            if left - end >= space:
                choice = i
                if size == width:
                    break
        if choice is None:
            tracks.append((right, width, [net]))
        else:
            _, size, group = tracks[choice]
            group.append(net)
            tracks[choice] = right, max(width, size), group
    return tracks


def _balance_neighbors(tracks, spans, a, b, first, last, fixed):
    """Reduce asymmetry in parallel runs alongside the two input tracks."""
    lo, hi = first - 1, last + 1
    if lo < 0 or hi >= len(tracks) or tracks[lo][1] != tracks[hi][1]:
        return
    if any(n in fixed for k in (lo, hi) for n in tracks[k][2]):
        return
    intervals = {n: (l, r) for l, r, n in spans}

    def parallel(net, index):
        left, right = intervals[net]
        return sum(max(0, min(right, intervals[n][1]) - max(left, intervals[n][0]))
                   for k in (index - 1, index + 1) for n in tracks[k][2])

    # Swapping equal-width neighbors leaves the input geometry unchanged.
    before = abs(parallel(a, first) - parallel(b, last))
    tracks[lo], tracks[hi] = tracks[hi], tracks[lo]
    if abs(parallel(a, first) - parallel(b, last)) >= before:
        tracks[lo], tracks[hi] = tracks[hi], tracks[lo]


def _balance_inputs(rows, circuit, tech, tracks, spans, outer, pins):
    """Order packed tracks to offset unequal trunk spans with the two gate risers."""
    pairs = [(side, p) for side, row in enumerate(rows) for p, _ in row.pairs if p.common_centroid]
    if not pairs:
        return tracks
    gates = {m.name: m.g for m in circuit.mos}
    lengths = {n: r - l for l, r, n in spans}
    fixed = set(outer)
    for side, pair in pairs:
        a, b = gates[pair.left], gates[pair.right]
        # Only reorder a pair with two dedicated gate landings on each net.
        if any(n in fixed or len(pins[n]) != 2 or any(e[0] != side for e in pins[n]) for n in (a, b)):
            continue
        if lengths[b] > lengths[a]:
            a, b = b, a
        # Keep rails at their respective edges. Whole tracks can move
        # without changing lateral clearances, track count or channel height.
        order = tracks[::-1] if side else tracks
        i, j = (next(k for k, (_, _, group) in enumerate(order) if n in group) for n in (a, b))
        if i == j or any(n in fixed for k in (i, j) for n in order[k][2]):
            continue
        rest = [track for k, track in enumerate(order) if k not in (i, j)]
        start = int(any(rail[0] == side for rail in outer.values()))
        stop = len(rest) - int(any(rail[0] != side for rail in outer.values()))
        # Leave an intervening signal track next to the wide supply
        # when possible, so neither input alone runs against the rail.
        if start and stop > start + 1:
            start += 1
        gap = (order[i][1] + order[j][1]) // 2 + tech.space
        target = tech.trunk * (lengths[a] - lengths[b])
        choices = []
        for k in range(start, stop + 1):
            choices.append((abs(target - 2 * tech.riser * gap), k))
            if k < stop:
                gap += rest[k][1] + tech.space
        _, end = min(choices)
        rest.insert(end, order[j])
        rest.insert(start, order[i])
        _balance_neighbors(rest, spans, a, b, start, end + 1, fixed)
        tracks = rest[::-1] if side else rest
        fixed.update((a, b))
    return tracks


def wide_nets(circuit):
    """Nets requiring a double-width trunk even without an explicit override."""
    return {"VDD", "VSS"} | {net for m in circuit.mos if m.fingers >= 8 for net in (m.s, m.d)}


def route(rows, circuit, tech: Tech, *, trunk_multipliers=None, port_sides=None) -> Channel:
    pins = defaultdict(list)
    for index, row in enumerate(rows):
        for net, x, y, via in row.pins:
            pins[net].append((index, x, y, via))
    if missing := set(circuit.ports) - pins.keys():
        raise ValueError(f"unconnected ports {missing}")
    wide = wide_nets(circuit)
    widths = {net: tech.trunk * (2 if net in wide else 1) for net in pins}
    for net, factor in (trunk_multipliers or {}).items():
        if net not in widths or type(factor) is not int or factor * tech.trunk < widths[net]:
            raise ValueError(f"invalid trunk width for {net} in {circuit.topology}")
        widths[net] = factor * tech.trunk
    west = min(row.left for row in rows if row.cells)
    east = max(row.right for row in rows if row.cells)
    fixed = {}
    for net, side in (port_sides or {}).items():
        if net not in circuit.ports or side not in ("west", "east"):
            raise ValueError(f"invalid port side for {net} in {circuit.topology}")
        fixed[net] = west if side == "west" else east
    limits = {}
    for net, ends in pins.items():
        xs = [x for _, x, _, _ in ends]
        limits[net] = min(xs) - tech.riser_end, max(xs) + tech.riser_end

    # Sweep the split between west- and east-facing ports. Two ports can
    # share a track only if their complete spans, including vias, clear.
    ports = sorted(circuit.ports, key=lambda n: (sum(limits[n]), n))
    rails = {row.rail[0]: (i, *row.rail[1:]) for i, row in enumerate(rows) if row.rail}
    well_gap = tech.isolation.well_space if all(row.has_well for row in rows) else 0
    best = None
    cuts = range(len(ports) + 1)
    if len(ports) > 96:
        # Flash systems expose hundreds of ideal decision and buffer nets.
        # Sample quartiles and the split that takes each port to its nearer edge.
        nearest = sum(sum(limits[n]) <= west + east for n in ports)
        cuts = sorted({nearest, *(round(i * len(ports) / 4) for i in range(1, 4))})
    for cut in cuts:
        sides = {net: west if i < cut else east for i, net in enumerate(ports)}
        sides.update(fixed)
        spans = [(min(l, sides.get(net, l)), max(r, sides.get(net, r)), net)
                 for net, (l, r) in limits.items()]
        tracks = _pack(spans, widths, tech.space)
        # A standalone MOS bank has a continuous tap bar across its face.
        # Widen it into the supply trunk if no other net shares that track.
        outer = {group[0]: rails[group[0]] for _, _, group in tracks
                 if len(group) == 1 and group[0] in rails}
        height = sum(w + tech.space for _, w, _ in tracks) + tech.space
        height -= sum(tech.space - edge for _, edge, _ in outer.values())
        padding = max(0, well_gap - height)
        length = sum(r - l for l, r, _ in spans)
        if best is None or (height + padding, length) < best[0]:
            best = (height + padding, length), tracks, spans, sides, outer, padding

    (_, length), tracks, spans, sides, outer, padding = best
    margins = [tech.space if row.cells else 0 for row in rows]
    if padding:
        # A supply trunk on a tap must move with its row. Two facing
        # PMOS banks can use at most one such trunk (VDD).
        margins[0 if "VDD" in outer and outer["VDD"][0] == 1 else 1] += padding
    for body, (index, edge, centre) in outer.items():
        margins[index] = edge
        # The rail touches the tap directly, so omit its two risers.
        pins[body] = [end for end in pins[body] if end[0] != index or end[2] != centre]

    # Pull other tracks towards the row with more connections to shorten risers.
    bias = {net: sum(1 if top else -1 for top, *_ in ends) for net, ends in pins.items()}

    def order(track):
        _, width, group = track
        side = 2 * outer[group[0]][0] - 1 if group[0] in outer else 0
        return side, sum(bias[n] for n in group) / (width + tech.space)

    y = margins[0]
    centres = {}
    ordered = _balance_inputs(rows, circuit, tech, sorted(tracks, key=order), spans, outer, pins)
    for _, width, group in ordered:
        for net in group:
            centres[net] = y + width // 2
        y += width + tech.space
    y += margins[1] - tech.space
    if tech.fin_pitch and rows[1].cells:
        # The upper bank is reflected about the channel, including its fin grid.
        y += -y % tech.fin_pitch
    trunks = {net: (l, r, centres[net], widths[net]) for l, r, net in spans}
    labels = {n: (x + (tech.riser_end if x == west else -tech.riser_end), centres[n]) for n, x in sides.items()}
    length += sum((y - centres[n] if top else centres[n]) - py
                  for n, ends in pins.items() for top, _, py, _ in ends)
    return Channel(y, len(tracks), labels, trunks, pins, length)
