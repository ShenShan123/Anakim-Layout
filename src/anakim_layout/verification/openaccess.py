"""Import a verified block into a new OpenAccess library and check its GDS readback."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

import gdstk

from . import pex, tools


def _nm(point):
    return tuple(round(v * 1000) for v in point)


def _polygon(polygon):
    # The writer can reverse the boundary or choose a different starting vertex.
    points = tuple(map(_nm, polygon.points))
    boundary = min(seq[i:] + seq[:i] for seq in (points, points[::-1]) for i in range(len(seq)))
    return polygon.layer, polygon.datatype, boundary


def _contents(cell):
    if cell.paths or any(obj.repetition.size for obj in (*cell.references, *cell.labels, *cell.polygons)):
        raise ValueError(f"unexpected path or array in {cell.name}")
    return dict(
        polygons=Counter(map(_polygon, cell.polygons)),
        labels=Counter((t.layer, t.texttype, t.text, _nm(t.origin)) for t in cell.labels),
        references=Counter((r.cell_name, _nm(r.origin), r.rotation, r.x_reflection, r.magnification)
                           for r in cell.references),
    )


def compare(original, output):
    """Compare cells individually so a flattened or moved instance cannot pass."""
    readback = gdstk.read_gds(str(output))
    cells = {c.name: c for c in readback.cells}
    if (readback.unit != original.unit or readback.precision != original.precision
            or len(cells) != len(readback.cells) or set(cells) != {c.name for c in original.cells}):
        raise ValueError("GDS units or cell inventory changed")
    counts = Counter(cells=len(cells))
    for cell in original.cells:
        actual = _contents(cells[cell.name])
        for kind, shapes in _contents(cell).items():
            if actual[kind] != shapes:
                raise ValueError(f"{kind} changed in {cell.name}")
            counts[kind] += shapes.total()
    return dict(counts)


def roundtrip(block, out, tool, *, layer_map=None, tech_file=None):
    info, c, source = pex.verified_layout(block)
    lib = gdstk.read_gds(str(source))
    top, = lib.top_level()
    if top.name != c.topology.upper() or lib.unit != 1e-6 or lib.precision != 1e-9:
        raise ValueError("unexpected GDS top or database units")
    common = ["-view", "layout", "-dbuPerUU", "1000"]
    if layer_map:
        common += ["-layerMap", layer_map.resolve(strict=True)]
    if tool == "virtuoso":
        definition = "cds.lib"
        options = ["-library", "anakim", "-cdslib", definition, *common]
        load = [tools.executable("strmin"), *options, "-strmFile", source.absolute()]
        if tech_file:
            load += ["-loadTechFile", tech_file.resolve(strict=True)]
        save = [tools.executable("strmout"), *options, "-topCell", top.name, "-strmFile", "readback.gds"]
        success = r"Translation completed\. '0' error\(s\) and '(\d+)' warning"
    elif tool == "custom-compiler" and not tech_file:
        definition = "lib.defs"
        options = ["-lib", "anakim", "-libDefFile", definition, *common]
        load = [tools.executable("importStream"), *options, "-gds", source.absolute()]
        save = [tools.executable("exportStream"), *options, "-cell", top.name, "-gds", "readback.gds"]
        success = r"Messages:\s+0 error, (\d+) warning"
    else:
        raise ValueError("--tech-file requires Virtuoso")
    out.mkdir(parents=True)
    (out / definition).touch()
    warnings = {}
    for name, command in (("import", load), ("export", save)):
        log = tools.run(out, name + ".log", command)
        match = re.search(success, log)
        if not match:
            raise ValueError(f"missing clean {tool} completion in {out / name}.log")
        warnings[name] = int(match[1])
    output = out / "readback.gds"
    result = dict(tool=tool, pdk=c.pdk, topology=c.topology, design_id=info["design_id"],
                  gds_sha256=info["gds_sha256"], readback_sha256=sha256(output.read_bytes()).hexdigest(),
                  library="anakim", definition=definition, warnings=warnings, **compare(lib, output))
    (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--block", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="new directory for the library and logs")
    parser.add_argument("--tool", required=True, choices=("virtuoso", "custom-compiler"))
    parser.add_argument("--layer-map", type=Path, help="optional stream layer map")
    parser.add_argument("--tech-file", type=Path, help="optional Virtuoso ASCII technology file")
    try:
        print(json.dumps(roundtrip(**vars(parser.parse_args())), indent=2))
    except (ValueError, OSError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
