"""Validate a saved full sweep without modifying the deliverables."""

import csv
from hashlib import sha256
import json
from math import prod
from pathlib import Path
import xml.etree.ElementTree as ET

import gdstk
import pytest

from anakim_layout import circuit, cli, layout, reference
from anakim_layout.verification import klayout as verify, parameters
from anakim_layout.tech import TECHS


ROOT = Path(__file__).resolve().parents[1]


def _prior_counts():
    """Subtract the training rows appended to existing cells in the ICsprout55 update."""
    counts = circuit.release_cells().copy()
    for phase in circuit.PHASES:
        manifest = json.loads((circuit.ANAKIM / "data/releases" / phase / "manifest.json").read_text())
        for pair, added in manifest["extension"]["added"].items():
            key = tuple(pair.split("/"))
            counts[key] -= sum(added.values())
    return {key: value for key, value in counts.items() if value}


def _audit_index(root, cells, decks):
    tree, choices = cli.inventory()
    representative_cells = cli.representative_cells(tree, choices, decks)
    summary = json.loads((root / "summary.json").read_text())
    with (root / "index.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert summary["clean"] and summary["passed"] == summary["layouts"] == len(rows) == len(cells)
    assert summary["topologies"] == len({n for n, _ in cells})
    assert {(r["topology"], r["pdk"]) for r in rows} == cells
    assert len({r["design_id"] for r in rows}) == len(rows)
    assert summary["decks"] == decks
    for r in rows:
        assert r["passed"] == r["drc_clean"] == r["lvs_clean"] == "True" and r["drc_violations"] == "0"
        assert r["category"] == tree[r["topology"]]
        assert r["representative"] == str((r["topology"], r["pdk"]) in representative_cells)
    for pdk in decks:
        total = sum(float(r["area_um2"]) for r in rows if r["pdk"] == pdk)
        assert summary["total_area_um2"][pdk] == round(total, 6)
        categories = {tree[t] for t, p in cells if p == pdk}
        assert summary["classes_passed"][pdk] == sorted(categories)
        examples = [r for r in rows if r["pdk"] == pdk and r["representative"] == "True"]
        assert {r["category"] for r in examples} == categories
        # Schematic corner results in the source release, independent of layout checks.
        exceptions = {"sky130": {"clockbank": 0, "tuning": 0, "receiver": 0, "transmitter": 0},
                      "freepdk45": {"pa": 2, "receiver": 0, "transmitter": 1},
                      "icsprout55": {"biasref": 1, "currentport": 0, "currentstage": 0, "lcstage": 2,
                                     "pa": 1, "passbank": 0, "receiver": 0, "rfstage": 2, "slicer": 0,
                                     "transmitter": 0, "tuning": 0},
                      "asap7": {"currentport": 0, "currentstage": 0, "lcstage": 0, "passbank": 0,
                                "receiver": 0, "slicer": 0, "transmitter": 1, "tuning": 0}}
        for r in examples:
            assert int(r["functional_corners"]) == exceptions.get(pdk, {}).get(r["category"], 3)
        controls = summary["negative_controls"][pdk]
        assert all(controls["lvs"][k] for k in ("open", "short", "swapped_inputs", "width", "fingers", "R", "C"))
    return rows


def test_fixed_release(expanded_cells):
    root = ROOT / "docs/release"
    cells = circuit.selected_cells(circuit.topologies(), TECHS)
    rows = _audit_index(root, cells, {p: verify.deck_info(t) for p, t in TECHS.items()})
    assert len(rows) == len({r["gds_sha256"] for r in rows}) == 7760
    assert sum(r["representative"] == "True" for r in rows) == 181
    with (ROOT / "docs/expanded/index.csv").open() as stream:
        previous = list(csv.DictReader(stream))
    with (root / "previous.csv").open() as stream:
        prior = {(r["topology"], r["pdk"]): r for r in csv.DictReader(stream)}
    assert len(prior) == 15
    assert [prior.get(k, r) for r in rows if (k := (r["topology"], r["pdk"])) in expanded_cells] == previous
    with (root / "sizes.csv").open() as stream:
        sizes = list(csv.DictReader(stream))
    summary = json.loads((root / "sizes.json").read_text())
    assert summary["clean"] and summary["released_only"] and not summary["errors"]
    assert summary["design_ids"] == sum(int(r["design_ids"]) for r in sizes) == 1716
    assert summary["tested"] == sum(int(r["tested"]) for r in sizes) == 1464
    classes = {r["category"] for r in rows} - {r["category"] for r in previous}
    assert len(classes) == 9
    assert {r["topology"] for r in sizes} == {r["topology"] for r in rows if r["category"] in classes}
    sources = circuit.source_hashes(circuit.topologies(), [r["topology"] for r in sizes])
    for r in sizes:
        assert r["released"] == r["tested"] == r["generated"] == r["drc_clean"] == r["lvs_clean"]
        assert r["source_sha256"] == sources[r["topology"]]
        assert int(r["design_ids"]) == circuit.release_cells()[r["topology"], r["pdk"]]


@pytest.mark.parametrize("pdk,topologies,endpoints,designs,released", [
    ("freepdk45", 211, 4258, 251756, 163831),
    ("asap7", 220, 4298, 251824, 163946),
])
def test_process_extremes(pdk, topologies, endpoints, designs, released):
    root = ROOT / "docs/release"
    summary = json.loads((root / f"{pdk}-extremes.json").read_text())
    with (root / f"{pdk}-extremes.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    tree = circuit.topologies()
    counts = _prior_counts()
    cells = {(n, p) for n, p in counts if p == pdk}
    assert len(rows) == len(cells) == topologies
    assert {(r["topology"], r["pdk"]) for r in rows} == cells
    assert summary["clean"] and summary["extremes"] and not summary["errors"]
    assert summary["tested"] == sum(int(r["tested"]) for r in rows) == endpoints
    assert summary["design_ids"] == sum(int(r["design_ids"]) for r in rows) == designs
    assert summary["released"] == sum(int(r["released"]) for r in rows) == released
    if pdk == "asap7":
        assert summary["negative_controls"][pdk]["lvs"]["missing_fin"] == ["fin geometry differs from active channels"]
    # These two historical endpoint sweeps predate the ICsprout55 LVS branch.
    decks = verify.deck_info(TECHS[pdk])
    decks["lvs"]["sha256"] = "61717a0ce2287ee09d50b8fc1fb1da8b3cdd27b1fd842a08d53306666e7d640b"
    assert summary["decks"] == {pdk: decks}
    assert verify.REQUIRED_RULES[pdk] <= summary["negative_controls"][pdk]["drc"].keys()
    sources = circuit.source_hashes(tree, [r["topology"] for r in rows])
    for r in rows:
        name = r["topology"]
        assert r["category"] == tree[name] and r["source_sha256"] == sources[name]
        assert int(r["design_ids"]) == counts[name, pdk]
        axes = parameters.axes(name, pdk)
        assert int(r["grid"]) == prod(map(len, axes.values()))
        count = prod(map(len, parameters.extremes(axes).values()))
        assert all(int(r[k]) == count for k in ("planned", "tested", "generated", "drc_clean", "lvs_clean"))


def test_expanded_sweep(expanded_cells):
    report = ROOT / "docs/expanded"
    # The archived sweep and optimized study used the same pre-FreePDK45 LVS deck.
    decks = json.loads((ROOT / "docs/release/optimized.json").read_text())["decks"]
    rows = _audit_index(report, expanded_cells, decks)
    summary = json.loads((report / "summary.json").read_text())
    controls = summary["negative_controls"]
    assert all(controls[p]["lvs"]["body"] == ["netlists differ"] for p in decks)
    retries = summary["stricter_lvs"]
    assert set(retries) == {f"{p}/{n}" for p in decks for n in ("bank_sensorhub_direct_104", "sys_sensorhub_direct_96")}
    assert all(v["resistor_tolerance"] == .005 for v in retries.values())
    assert max(int(r["mos"]) for r in rows) == 1532
    systems = [r for r in rows if r["topology"] in circuit.modules()]
    assert len(systems) == 112
    assert all(int(r["mos"]) >= 101 for r in systems)
    with (report / "baseline.csv").open() as stream:
        before = {(r["pdk"], r["topology"], r["design_id"]): float(r["area_um2"]) for r in csv.DictReader(stream)}
    # The fixed-design comparison predates the module release.
    comparable = [r for r in rows if r["topology"] not in circuit.modules()]
    assert before.keys() == {(r["pdk"], r["topology"], r["design_id"]) for r in comparable}
    for pdk in decks:
        subset = [r for r in rows if r["pdk"] == pdk]
        assert all(len(r["gds_sha256"]) == 64 for r in subset)
        assert sum(float(r["area_um2"]) for r in comparable if r["pdk"] == pdk) < sum(
            v for (p, _, _), v in before.items() if p == pdk)
        assert all(int(r["symmetry_pairs"]) >= 2 for r in subset if r["category"] in ("ota", "comparator"))


def test_expanded_sizing_evidence():
    root = ROOT / "docs/coverage"
    counts = _prior_counts()
    with (root / "sizing.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    tree = circuit.topologies()
    with (ROOT / "docs/expanded/index.csv").open() as stream:
        cells = {(r["topology"], r["pdk"]) for r in csv.DictReader(stream)}
    assert len(rows) == len(cells) and {(r["topology"], r["pdk"]) for r in rows} == cells
    sources = circuit.source_hashes(tree, {n for n, _ in cells})
    for row in rows:
        name, pdk = row["topology"], row["pdk"]
        assert row["category"] == tree[name] and row["source_sha256"] == sources[name]
        grid = parameters.axes(name, pdk)
        assert int(row["grid"]) == prod(map(len, grid.values()))
        assert 0 < int(row["released_readback"]) <= int(row["design_ids"]) == counts[name, pdk]
        endpoints = prod(map(len, parameters.extremes(grid).values()))
        assert all(int(row[k]) == endpoints for k in ("endpoints", "endpoint_drc", "endpoint_lvs"))
        assert 0 <= int(row["stricter_lvs"]) <= endpoints
    assert sum(int(r["released_readback"]) for r in rows) == 345_257
    assert sum(int(r["stricter_lvs"]) for r in rows) == 37


def test_block_preview_evidence():
    root = ROOT / "docs/coverage"
    with (root / "templates.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    report = json.loads((root / "templates.json").read_text())
    assert report["clean"] and report["template_preview"] and report["passed"] == len(rows) == 2129
    assert len({r["topology"] for r in rows}) == len(rows)
    for row in rows:
        assert row["pdk"] == "sky130" and row["grid_readback"] == "64"
        assert row["preview_drc"] == row["preview_lvs"] == "True"
        assert row["endpoint_drc"] == row["endpoint_lvs"] == "4"
        assert len(row["preview_gds_sha256"]) == len(row["source_sha256"]) == 64
    if blocks := circuit.blocks():
        assert {r["topology"]: r["category"] for r in rows} == blocks
        assert {r["topology"]: r["source_sha256"] for r in rows} == circuit.source_hashes(blocks, blocks)


@pytest.mark.skipif(not (ROOT / "layouts/index.csv").is_file(), reason="saved layouts unavailable")
def test_all_saved_layouts(tmp_path):
    root = ROOT / "layouts"
    if json.loads((root / "summary.json").read_text())["topologies"] == len(circuit.topologies()):
        cells = circuit.selected_cells(circuit.topologies(), TECHS)
        decks = {p: verify.deck_info(t) for p, t in TECHS.items()}
    else:
        # The original corpus and its exhaustive parameter report used the same decks.
        decks = json.loads((ROOT / "docs/parameters.json").read_text())["decks"]
        cells = {(n, p) for (n, p), count in circuit.release_cells().items() if p in decks and count == 4096}
    rows = _audit_index(root, cells, decks)
    with (ROOT / "docs/expanded/index.csv").open() as stream:
        current = {(r["topology"], r["pdk"]): r for r in csv.DictReader(stream)}
    benches = {phase: json.loads((circuit.ANAKIM / "data/releases" / phase / "manifest.json").read_text())["benches"]
               for phase in circuit.PHASES}
    for row in rows:
        new = current[row["topology"], row["pdk"]]
        assert all(row[k] == new[k] for k in ("design_id", "mos", "fingers", "resistors", "capacitors"))
        _audit_layout(root, row, benches, tmp_path, new)


def _device_masks(lib, tech):
    """Compare device masks relative to the diffusion origin, allowing new routing bars."""
    result = {}
    layers = {tech.layers[k] for k in ("diff", "poly", "contact", "via1", "met1", "nplus", "pplus")}
    for cell in lib.cells:
        if not cell.name.startswith(("nmos_w", "pmos_w")):
            continue
        diffusion, = cell.get_polygons(layer=tech.layers["diff"][0], datatype=tech.layers["diff"][1])
        origin = diffusion.bounding_box()[0]
        result[cell.name] = [
            (p.layer, p.datatype, tuple(round(v * 1000) for v in (p.points - origin).flat))
            for p in cell.polygons if (p.layer, p.datatype) in layers]
    return result


def _channels(lib, tech):
    top, = lib.top_level()
    def shapes(key):
        layer, datatype = tech.layers[key]
        return top.get_polygons(layer=layer, datatype=datatype)

    gates = gdstk.boolean(shapes("diff"), shapes("poly"), "and", precision=0.001)
    return sorted((round((x1 - x0) * 1000), round((y1 - y0) * 1000))
                  for (x0, y0), (x1, y1) in (g.bounding_box() for g in gates))


def _audit_layout(root, row, benches, tmp_path, current=None):
    gds = root / row["gds"]
    work = gds.parent
    record = json.loads((root / row["report"]).read_text())
    assert row["passed"] == "True" and record["passed"], gds
    assert row["drc_clean"] == row["lvs_clean"] == "True" and row["drc_violations"] == "0"
    assert record["drc"]["clean"] and not record["drc"]["violations"]
    assert row["design_id"] == record["design_id"]
    assert sha256(gds.read_bytes()).hexdigest() == record["gds_sha256"]
    dut = circuit.ANAKIM / record["source"]
    assert sha256(dut.read_bytes()).hexdigest() == record["source_sha256"]
    assert record["source_sha256"] == benches[record["phase"]][record["source"]]
    c = circuit.load(row["topology"], row["pdk"], record["sizes"])
    reference.check_instances(c)
    tech = TECHS[c.pdk]
    rebuilt = tmp_path / gds.name
    info = layout.write_gds(c, tech, rebuilt)
    parameters.check_readback(c, tech, rebuilt, info)
    if current:
        assert sha256(rebuilt.read_bytes()).hexdigest() == current["gds_sha256"]
        assert info["area_um2"] == float(current["area_um2"])
        assert len(info["symmetry_pairs"]) == int(current["symmetry_pairs"])
    if "symmetry_pairs" in record:
        assert rebuilt.read_bytes() == gds.read_bytes(), gds
        assert info["symmetry_pairs"] == record["symmetry_pairs"]
    else:
        old, new = gdstk.read_gds(str(gds)), gdstk.read_gds(str(rebuilt))
        if any(p.get("pattern") == "ABBA" for p in info["symmetry_pairs"]):
            # The split strips intentionally change contacts and gate bars.
            assert _channels(old, tech) == _channels(new, tech)
            mirror = tmp_path / "mirror.gds"
            layout.write_gds(c, tech, mirror, common_centroid=False)
            original = gdstk.read_gds(str(mirror))
            assert _device_masks(old, tech) == _device_masks(original, tech)
            common = _device_masks(new, tech)
            for name, masks in _device_masks(old, tech).items():
                if name in common:
                    assert common[name] == masks
        else:
            assert _device_masks(old, tech) == _device_masks(new, tech)
    ref = reference.spice(c.topology, c.sizes, c.ports, tech.length / 1000, fin_pitch_nm=tech.fin_pitch)
    assert ref == (work / "reference.cir").read_text()
    lib = gdstk.read_gds(str(gds))
    top, = lib.top_level()
    (x0, y0), (x1, y1) = top.bounding_box()
    width, height = round((x1 - x0) * 1000), round((y1 - y0) * 1000)
    assert width == record["width_nm"] == int(row["width_nm"])
    assert height == record["height_nm"] == int(row["height_nm"])
    assert width * height / 1e6 == record["area_um2"] == float(row["area_um2"])
    assert record["routing_tracks"] == int(row["routing_tracks"])
    assert record["channel_nm"] == int(row["channel_nm"])
    assert top.name == c.topology.upper()
    assert lib.precision == 1e-9
    assert all(round(v * 1000) % tech.grid == 0 for p in top.get_polygons() for v in p.points.flat), gds
    assert sorted(label.text for label in top.labels) == c.ports
    report = ET.parse(work / "drc.lyrdb").getroot()
    assert report.findtext("top-cell") == top.name
    assert len(report.findall("./categories//category")) == int(row["drc_rules"])
    assert report.find("items") is not None and report.find(".//item") is None
    database = (work / "lvs.lvsdb").read_text()
    assert database.startswith("#%lvsdb-klayout")
    assert f"X({top.name} {top.name} 1" in database and "M(E " not in database
    assert f".SUBCKT {top.name} " in (work / "extracted.cir").read_text()
    lvs = record["lvs"]
    assert lvs["matched"] and lvs["clean"] and not lvs["reasons"]
    assert sorted(lvs["pins"]) == c.ports
    assert sorted(map(tuple, lvs["fingers"])) == verify.finger_groups(c, tech)
