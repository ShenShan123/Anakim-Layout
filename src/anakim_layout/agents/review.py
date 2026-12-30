"""Export a read-only HTML review of one journaled candidate, with no external assets."""

import argparse
import json
from pathlib import Path

import gdstk
import numpy as np

from anakim_layout import circuit, views
from . import connectivity, evidence, interface, jobs, media, observations
from .session import Session
from .store import digest, file_hash, read


def _samples(path, column):
    """Retain extrema per sample bin for display. Never score the downsampled table."""
    data = np.loadtxt(path, ndmin=2, usecols=(0, column))
    if len(data) < 2 or not np.isfinite(data).all() or not np.all(np.diff(data[:, 0]) > 0):
        raise ValueError("invalid transient samples")
    if len(data) > 2000:
        keep = [0, len(data)-1]
        for indices in np.array_split(np.arange(len(data)), 999):
            y = data[indices, 1]
            keep.extend([indices[y.argmin()], indices[y.argmax()]])
        data = data[sorted(set(keep))]
    data[:, 0] *= 1e9
    return data.tolist()


def _measurements(root, candidate, nets):
    sim = candidate["simulation"]
    if not sim.get("extraction"):
        sim = candidate.get("extraction", {})
    if sim.get("status") not in ("pass", "failed"):
        return {}
    ext = sim["extraction"]
    directory = root / sim["directory"]
    graph = ext["graph"]
    if file_hash(directory / graph) != sim["evidence"][graph]:
        raise ValueError("stale RC graph")
    for a, b, value in read(directory / graph)["coupling_ff"]:
        for net, other in ((a, b), (b, a)):
            if net in nets:
                nets[net]["coupling"][other] = value
    for name, item in nets.items():
        item.update(load=ext["cap_ff"].get(name), segments=ext["wire_segments"].get(name, 0),
                    lumped=name in ext["lumped_nets"])
        for entry in observations.traces(candidate, name):
            if entry["stage"] != "simulation":
                continue
            path = directory / entry["path"]
            if file_hash(path) != entry["sha256"] or entry["sha256"] != sim["evidence"][entry["path"]]:
                raise ValueError("stale waveform")
            item["samples"][entry["corner"]] = _samples(path, entry["column"])
    return dict(extractor=ext.get("extractor", "magic"), resistors=ext["wire_r"], capacitors=ext["wire_c"],
                corners=sim.get("corners", []), sha256=sim["evidence"][graph])


def review(session, candidate=None, diagnostic_gds=None):
    state, manifest = session.store.state(), session.manifest
    c = jobs.candidate(state, candidate if candidate is not None else state["best"] or state["fallback"])
    evidence.validate(session.root, manifest, c)
    frame = observations.frame(session.root, manifest, c, session.tech)
    scene = media.Scene(frame)
    if digest(circuit.graph(session.design.topology)) != frame.plan["inputs"]["graph_sha256"]:
        raise ValueError("changed circuit graph")
    network = session.network()
    data = interface.measure(scene)
    terminals = observations.terminals(network)
    nets = {n: dict(port=data["ports"].get(n), terminals=terminals[n], wire=scene.net(n)["wire_nm"],
                    coupling={}, samples={}) for n in scene.route["trunks_nm"]}
    # A fault example is a separate, operator-provided GDS. Never attach
    # verification, extracted loads or traces from the reference candidate.
    gds = diagnostic_gds or frame.gds
    expected = file_hash(gds) if diagnostic_gds else c["gds_sha256"]
    if diagnostic_gds:
        top, = gdstk.read_gds(gds, unit=1e-9).top_level()
        if top.name != scene.top.name:
            raise ValueError("different top cell for diagnosis")
    else:
        top = scene.top
    trace = connectivity.trace(top, session.tech, scene.route)
    layers = [*connectivity.LAYERS, "diff", "poly", "contact"]
    view = views.render(gds, session.tech, viewport_nm=scene.bounds, layers=layers,
                        channel_only=scene.large or bool(diagnostic_gds))
    if view.metadata["gds_sha256"] != expected:
        raise ValueError("changed GDS during review")
    graph = observations.graph(network, frame.plan)
    parent = c["parent"]
    movement = {}
    if parent and not diagnostic_gds:
        parent_frame = observations.frame(session.root, manifest, jobs.candidate(state, parent), session.tech)
        movement = interface.compare(interface.measure(media.Scene(parent_frame)), data)
    return dict(topology=network.topology, pdk=network.pdk, design=session.design.design_id,
                size_unit=session.tech.size_unit,
                candidate=view.metadata["gds_sha256"], parent=parent, diagnostic=bool(diagnostic_gds),
                physical="unchecked" if diagnostic_gds else c["physical"]["status"],
                simulation="unchecked" if diagnostic_gds else c["simulation"]["status"],
                violations=[] if diagnostic_gds else c["violations"], locks=manifest.get("locks", {}),
                movement=movement, nets=nets, devices={d["name"]: d for d in graph["devices"]},
                rc={} if diagnostic_gds else _measurements(session.root, c, nets),
                groups=scene.groups, refs=scene.refs, bounds=scene.bounds, trace=trace, svg=view.svg,
                interface=data, channel_only=bool(view.metadata.get("scope")))


def export(session, output, candidate=None, diagnostic_gds=None):
    data = review(session, candidate, diagnostic_gds)
    template = Path(__file__).with_suffix(".html").read_text()
    payload = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    with Path(output).open("x") as stream:
        stream.write(template.replace("/*DATA*/", payload))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--candidate", help="candidate ID, defaults to the best or physical fallback")
    parser.add_argument("--diagnose", type=Path, help="compare a separate GDS to this candidate's channel endpoints")
    parser.add_argument("--out", type=Path, required=True, help="new local HTML file")
    args = parser.parse_args()
    try:
        export(Session(args.session), args.out, args.candidate, args.diagnose)
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
