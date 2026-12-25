"""Route facing rows using staggered met3 risers and shared met2 tracks."""

from collections import defaultdict
from dataclasses import dataclass

from anakim_layout.tech import Tech


@dataclass
class Channel:
    height: int
    tracks: int
    labels: dict
    trunks: dict  # net -> (left, right, centre, width)
    pins: dict
    length: int  # Total horizontal and vertical wire length, in nm

    def draw(self, wires, tech: Tech):
        via_half = tech.cut["via2"][0] // 2
        half = tech.riser // 2
        for net, (left, right, y, width) in self.trunks.items():
            wires.rect(tech.layers["met2"], left, y - width // 2, right, y + width // 2)
            for top, x, py, via in self.pins[net]:
                landing = self.height - py if top else py
                wires.rect(tech.layers["met3"], x - half, min(y, landing) - tech.riser_end,
                           x + half, max(y, landing) + tech.riser_end)
                for cy in ([y, landing] if via else [y]):
                    wires.rect(tech.layers["via2"], x - via_half, cy - via_half, x + via_half, cy + via_half)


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


def route(rows, circuit, tech: Tech) -> Channel:
    pins = defaultdict(list)
    for index, row in enumerate(rows):
        for net, x, y, via in row.pins:
            pins[net].append((index, x, y, via))
    if missing := set(circuit.ports) - pins.keys():
        raise ValueError(f"unconnected ports {missing}")
    wide = {"VDD", "VSS"} | {net for m in circuit.mos if m.fingers >= 8 for net in (m.s, m.d)}
    widths = {net: tech.trunk * (2 if net in wide else 1) for net in pins}
    west = min(row.left for row in rows if row.cells)
    east = max(row.right for row in rows if row.cells)
    limits = {}
    for net, ends in pins.items():
        xs = [x for _, x, _, _ in ends]
        limits[net] = min(xs) - tech.riser_end, max(xs) + tech.riser_end

    # Sweep the split between west- and east-facing ports. Two ports can
    # share a track only if their complete spans, including vias, clear.
    ports = sorted(circuit.ports, key=lambda n: (sum(limits[n]), n))
    rails = {row.rail[0]: (i, *row.rail[1:]) for i, row in enumerate(rows) if row.rail}
    best = None
    for cut in range(len(ports) + 1):
        sides = {net: west if i < cut else east for i, net in enumerate(ports)}
        spans = [(min(l, sides.get(net, l)), max(r, sides.get(net, r)), net)
                 for net, (l, r) in limits.items()]
        tracks = _pack(spans, widths, tech.space)
        # A standalone MOS bank has a continuous tap bar across its face.
        # Widen it into the supply trunk if no other net shares that track.
        outer = {group[0]: rails[group[0]] for _, _, group in tracks
                 if len(group) == 1 and group[0] in rails}
        height = sum(w + tech.space for _, w, _ in tracks) + tech.space
        height -= sum(tech.space - edge for _, edge, _ in outer.values())
        length = sum(r - l for l, r, _ in spans)
        if best is None or (height, length) < best[0]:
            best = (height, length), tracks, spans, sides, outer

    (_, length), tracks, spans, sides, outer = best
    margins = [tech.space if row.cells else 0 for row in rows]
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
    for _, width, group in sorted(tracks, key=order):
        for net in group:
            centres[net] = y + width // 2
        y += width + tech.space
    y += margins[1] - tech.space
    trunks = {net: (l, r, centres[net], widths[net]) for l, r, net in spans}
    labels = {n: (x + (tech.riser_end if x == west else -tech.riser_end), centres[n]) for n, x in sides.items()}
    length += sum((y - centres[n] if top else centres[n]) - py
                  for n, ends in pins.items() for top, _, py, _ in ends)
    return Channel(y, len(tracks), labels, trunks, pins, length)
