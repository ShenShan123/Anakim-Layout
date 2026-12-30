from dataclasses import replace
import gzip
import json
import xml.etree.ElementTree as ET

import gdstk
import pytest

from anakim_layout import build, circuit, cli, layout, reference
from anakim_layout.devices import mos, passives
from anakim_layout.devices.geometry import to_gdstk
from anakim_layout.verification import klayout as verify, parameters
from anakim_layout.tech import GF180, SKY130, TECHS


def test_representatives_cover_actual_dut_tree(expanded_cells, fixed_counts, balance55):
    tree, choices = cli.inventory()
    duts = list((circuit.ANAKIM / "circuits").rglob("dut.sp"))
    known = tree | circuit.pending_templates() | circuit.pending_modules() | circuit.pending_sources()
    assert not circuit.selected_cells(circuit.pending_sources(), TECHS)
    assert not circuit.selected_cells(circuit.pending_modules(), TECHS)
    assert {n for n, _ in expanded_cells} <= tree.keys() - circuit.blocks().keys()
    assert len(known) == len(duts)
    assert all(known[p.parent.name] == p.parent.parent.name for p in duts)
    assert len({tree[n] for n, _ in expanded_cells}) == 33
    assert set(choices) == set(tree.values())
    assert all(tree[t] == cat for cat, t in choices.items())
    current = circuit.selected_cells(tree, TECHS)
    assert {name for name, _ in current} == set(tree)
    cells = set(fixed_counts)
    assert cells <= current
    assert (len({n for n, _ in cells}), len(choices), len(cells)) == (7078, 42, 7760)
    assert sum(fixed_counts.values()) == 1_095_404
    assert {t for t, p in cells if p == "sky130"} == {n for n, _ in cells}
    assert sum(p == "gf180mcu" for _, p in cells) == 203
    assert sum(p == "freepdk45" for _, p in cells) == 212
    assert sum(p == "asap7" for _, p in cells) == 221
    assert sum(p == "icsprout55" for _, p in cells) == 46
    modules = circuit.selected_cells(circuit.modules(), TECHS)
    added = {(n, "icsprout55") for n in circuit.modules() if n in balance55}
    assert added <= modules and len(modules - added) == 228
    examples = cli.representative_cells(tree, choices, TECHS)
    assert len(examples) == 181
    assert {("ai_csva", "asap7"), ("ai_mixer", "asap7"), ("blk_at_1410", "asap7")} <= examples
    assert {("ai_cva", "freepdk45"), ("ai_mixer", "freepdk45"),
            ("port_at_0235", "sky130"), ("port_at_0497", "sky130")} <= examples
    for pdk in TECHS:
        assert {tree[t] for t, p in cells if p == pdk} == {
            tree[t] for t, p in examples if p == pdk}


@pytest.mark.parametrize("name", ["gap_gym_fe_09", "gap_gym_fe_25"])
def test_facing_pmos_wells_keep_clearance_and_tap_access(name, tmp_path):
    tech = SKY130
    c = circuit.load(name, tech.name, dict(width=1100, mir=750))
    rows, channel = layout.plan(c, tech)
    assert all(row.has_well for row in rows)
    side, = (i for i, row in enumerate(rows) if row.rail)
    net, edge, _ = rows[side].rail
    _, _, y, width = channel.trunks[net]
    assert (channel.height - y if side else y) - width // 2 == edge
    path = tmp_path / "wells.gds"
    layout.write_gds(c, tech, path)
    top, = gdstk.read_gds(str(path)).top_level()
    layer, datatype = tech.layers["nwell"]
    wells = top.get_polygons(layer=layer, datatype=datatype)
    lower, upper = sorted((p.bounding_box() for p in wells), key=lambda box: box[0][1])
    assert round(1000 * (upper[0][1] - lower[1][1])) == channel.height == tech.isolation.well_space


def test_source_registry_cannot_override_released_or_preview_duts(tmp_path, monkeypatch):
    folder = tmp_path / "configs/spaces"
    folder.mkdir(parents=True)
    monkeypatch.setattr(circuit, "ANAKIM", tmp_path)
    monkeypatch.setattr(circuit, "graphs", lambda: {"released": {"class": "mux"}})
    monkeypatch.setattr(circuit, "pending_templates", lambda: {"preview": "mux"})
    monkeypatch.setattr(circuit, "pending_modules", lambda: {})
    specs = {n: dict(source="dataset", category="mux") for n in ("released", "preview", "pending")}
    specs.update(variant=dict(new=True, category="mux", parent="released"),
                 unknown=dict(new=True, category="mux", parent="missing"),
                 unrelated=dict(new=True, category="ldo", parent="released"))
    (folder / "imports.json").write_text(json.dumps(dict(circuits=specs)))
    (folder / "options.json").write_text(json.dumps(["unrelated"]))
    standalone = {"new_ref": dict(new=True, category="bandgap"),
                  "wrong_family": dict(new=True, category="mux"),
                  "unmarked": dict(category="bandgap")}
    (folder / "references.json").write_text(json.dumps(dict(circuits=standalone)))
    assert circuit.pending_sources.__wrapped__() == {"pending": "mux", "variant": "mux", "new_ref": "bandgap"}
    specs["pending"]["category"] = "gainstage"
    (folder / "more.json").write_text(json.dumps(dict(circuits=specs)))
    with pytest.raises(ValueError, match="conflicting categories"):
        circuit.pending_sources.__wrapped__()


def test_single_process_release_and_exact_selection():
    rows = build.select("currentstage", {"sky_at_0772"}, set(TECHS))
    row, = rows
    assert row.pdk == "sky130" and set(row.corners) == {"TT", "FF", "SS"}
    assert build.select(row.category, {row.topology}, {row.pdk}, row.design_id) == rows
    with pytest.raises(ValueError, match="no released sizing"):
        build.select(row.category, {row.topology}, {"gf180mcu"})
    with pytest.raises(ValueError, match="no matching design"):
        build.select(row.category, {row.topology}, {row.pdk}, "missing")


def test_selection_rejects_truncated_table(monkeypatch):
    sample = circuit.Design("phase5", "currentstage", "sky_at_0772", "sky130", "one", {})
    monkeypatch.setattr(circuit, "released", lambda *args: [sample])
    with pytest.raises(ValueError, match="expected 12 released designs"):
        build.select(sample.category, {sample.topology}, {sample.pdk})
    assert build.select(sample.category, {sample.topology}, {sample.pdk}, "one") == [sample]


@pytest.mark.parametrize("rows, problem", [
    (["TT,600", "FF,600"], "unexpected corner set"),
    (["TT,600", "FF,600", "SS,600", "TT,600"], "duplicate corner"),
    (["TT,600", "FF,750", "SS,600"], "inconsistent release rows"),
])
def test_bad_release_rows_are_not_silently_merged(tmp_path, monkeypatch, rows, problem):
    folder = tmp_path / "data/releases/phase1"
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({"variables": {"test": ["width"]}}))
    with gzip.open(folder / "test.csv.gz", "wt") as stream:
        stream.write("topology,pdk,design_id,functionality,corner,width\n")
        for row in rows:
            stream.write(f"sample,sky130,id,functional,{row}\n")
    monkeypatch.setattr(circuit, "ANAKIM", tmp_path)
    with pytest.raises(ValueError, match=problem):
        circuit.released("test", {"sample"}, {"sky130"})


@pytest.mark.parametrize("field", ["inp", "minp"])
def test_reject_fractional_mos_geometry(field):
    sizes = next(parameters.combinations("ota_5t", "sky130"))
    sizes[field] += .25
    with pytest.raises(ValueError, match="positive integer"):
        circuit.load("ota_5t", "sky130", sizes)


def test_reference_rejects_lost_control_and_spurious_port():
    c = circuit.load("flash_3b", "sky130", dict(width=1100, rk=2))
    reference.check_instances(c)
    for ports in (sorted(set(c.ports) - {"T2"}), sorted([*c.ports, "OUT"])):
        with pytest.raises(ValueError, match="physical interface"):
            reference.check_instances(replace(c, ports=ports))
    with pytest.raises(ValueError, match="physical interface"):
        reference.check_instances(replace(c, left_out={}))


def test_flat_preview_includes_explicit_and_behavioral_sense_nodes(tmp_path, monkeypatch):
    name = "sense_probe"
    folder = tmp_path / "circuits" / "flash" / name
    folder.mkdir(parents=True)
    (folder / "dut.sp").write_text(""".subckt sense_probe out vss
R1 tap1 tap2 10k
R2 tap2 tap3 10k
E1 out vss tap1 tap2 1
G2 out vss cur='v(tap3,vss)*2'
.ends sense_probe
""")
    for reader in (circuit, reference):
        monkeypatch.setattr(reader, "ANAKIM", tmp_path)
        monkeypatch.setattr(reader, "graphs", lambda: {})
        monkeypatch.setattr(reader, "pending_templates", lambda: {name: "flash"})
    c = circuit.load(name, "sky130", {})
    reference.check_instances(c)
    assert c.ports == ["TAP1", "TAP2", "TAP3"]


def test_registered_templates_are_separate_from_releases():
    pending = circuit.pending_templates()
    assert not circuit.selected_cells(pending, TECHS)
    cells = build.template_cells(pending, TECHS)
    assert {t for t, _ in cells} == set(pending)
    for name, pdk in cells:
        row = build.preview(name, pdk)
        assert row.design_id is None and not row.corners
        c = circuit.load(name, pdk, row.sizes)
        reference.check_instances(c)
        assert c.mos
        if name == "git_tobi_ptat":
            assert {"E1", "E8", "SINK"}.issubset(m.name for m in c.mos)
        if name == "git_hd_sensor":
            assert set(c.left_out) == {"Rp1", "Rp2", "Rm1", "Rm2", "Eread", "Rout"}


def test_sky130_blocks_and_external_winding_resistance():
    blocks = circuit.blocks()
    if not blocks:
        pytest.skip("no building-block registry")
    pending = blocks.keys() & circuit.pending_templates().keys()
    released = circuit.selected_cells(blocks, TECHS)
    extra = {"blk_at_0386", "blk_at_0749", "blk_at_1148", "blk_at_1410", "blk_at_2237"}
    assert released | build.template_cells(pending, TECHS) == (
        {(n, "sky130") for n in blocks} | {(n, p) for n in extra for p in ("asap7", "icsprout55")})
    for name in ("blk_at_1781_output", "blk_at_0757_clock"):
        c = circuit.load(name, "sky130", dict(width=1100, mir=1100))
        reference.check_instances(c)
        assert c.mos and c.ports
    c = circuit.load("blk_at_1182", "sky130", dict(width=1100, mir=1100))
    reference.check_instances(c)
    assert {f"RL{i}" for i in range(2, 12)} == {n for n in c.left_out if n.startswith("R")}
    assert len(c.passives) == 14 and sum(p.kind == "C" for p in c.passives) == 8
    assert {"VOUT1", "VOUT2", "N22", "N23"} <= set(c.ports)
    assert not any(n.startswith("WIREL") for n in c.ports)


def test_source_response_winding_nodes_are_private():
    for name, exclusions in circuit.scope().items():
        if not name.startswith(("gap_at_", "port_at_")) or name not in circuit.graphs():
            continue
        instances = circuit.graph(name)["instances"]
        c = circuit.load(name, "sky130", next(parameters.combinations(name, "sky130")))
        for resistor in exclusions:
            if not resistor.startswith("RL"):
                continue
            winding = resistor[1:]
            wire = "wire" + winding
            assert instances[resistor]["definition"].split()[3:] == ["1"]
            assert {k for k, v in instances.items() if wire in v["terminals"].values()} == {winding, resistor}
            assert {winding, resistor} <= c.left_out.keys()
            assert wire.upper() not in c.ports


def test_imported_external_devices_and_supply_names():
    c = circuit.load("sky_at_1197", "sky130", dict(width=900, mir=1100))
    reference.check_instances(c)
    assert len(c.mos) == 39 and len(c.passives) == 5
    assert c.left_out == {"L39": "off-chip inductor", "D46": "external diode"}
    assert {"N24", "N27", "N31", "N34"}.issubset(c.ports)
    c = circuit.load("sky_at_2451", "sky130", dict(width=900, mir=3000))
    reference.check_instances(c)
    assert "VIN1" in c.ports and "VDD" not in c.ports
    assert {m.b for m in c.mos if m.kind == "pmos"} == {"VIN1"}


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
@pytest.mark.parametrize("name,mos_count,resistors", [
    ("linear_deg_105", 526, 424), ("shunt_gated_127", 509, 256),
    ("flash_preamp_6b", 883, 129), ("string_tree_7b", 522, 128),
    ("sys_flash_edge_128", 1532, 128),
])
def test_large_arrays(tech, name, mos_count, resistors, tmp_path):
    width = 1 if tech.fin_pitch else 600
    c = circuit.load(name, tech.name, dict(width=width, mir=width, rk=40))
    reference.check_instances(c)
    assert (len(c.mos), len(c.passives)) == (mos_count, resistors)
    if c.category == "rdac":
        assert set(c.ports) == {"VDD", "VSS", "OUT"} | {f"B{i}" for i in range(7)}
    gds = tmp_path / "array.gds"
    info = layout.write_gds(c, tech, gds)
    parameters.check_readback(c, tech, gds, info)
    parts = [i for i in info["instances"] if i.get("kind") == "R"]
    assert len(parts) == resistors
    assert {i["name"] for i in parts} == {p.name for p in c.passives}
    assert all(abs(i["drawn"] / i["nominal"] - 1) <= .01 for i in parts)
    assert len({i["cell"] for i in parts}) == len({p.value for p in c.passives})
    assert info["routing_tracks"] < mos_count // 2
    pairs = {(p["left"], p["right"]): p["axis_nm"] for p in info["symmetry_pairs"]}
    if name == "sys_flash_edge_128":
        assert len(c.ports) == 385 and set(info["ports_nm"]) == set(c.ports)
        assert len(info["ports_nm"]) > info["routing_tracks"]
    elif c.category in ("linearizer", "flash"):
        for i in range(105 if c.category == "linearizer" else 63):
            assert (f"XS{i}_1", f"XS{i}_2") in pairs
            assert (f"XS{i}_3", f"XS{i}_4") in pairs
            if c.category == "linearizer":
                assert (f"XS{i}_RD1", f"XS{i}_RD2") in pairs
            else:
                assert pairs[f"XS{i}_1", f"XS{i}_2"] == pairs[f"XS{i}_6", f"XS{i}_7"]
                assert pairs[f"XS{i}_3", f"XS{i}_4"] == pairs[f"XS{i}_9", f"XS{i}_14"]


@pytest.mark.skipif(not verify.available(), reason="requires KLayout")
@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_independent_body_wells(tech, tmp_path):
    name = "lb_twostagea_a81_5"
    c = circuit.load(name, tech.name, next(parameters.combinations(name, tech.name, preview=True)))
    reference.check_instances(c)
    gds = tmp_path / "wells.gds"
    info = layout.write_gds(c, tech, gds, cache=layout.SweepCache())
    parameters.check_readback(c, tech, gds, info)
    lib = gdstk.read_gds(str(gds))
    top, = lib.top_level()
    # Five independently biased NMOS groups, plus the VSS bank on twin-well FreePDK45.
    if tech.fin_pitch:
        layer, dt = tech.layers["nwell"]
        assert sum(ref.cell_name.startswith("ring_iso_") for ref in top.references) == 5
    else:
        explicit = "pwell" in tech.layers
        layer, dt = tech.layers["pwell" if explicit else "dnwell"]
        assert len(top.get_polygons(layer=layer, datatype=dt)) == (6 if explicit else 5)
    ref = reference.spice(name, c.sizes, c.ports, tech.length / 1000, fin_pitch_nm=tech.fin_pitch)
    assert verify.drc(tech, gds, tmp_path)["clean"]
    assert verify.lvs(tech, gds, ref, verify.finger_groups(c, tech), c.ports, tmp_path)["clean"]
    # Remove the well mask while leaving the body contacts and routing intact.
    for cell in lib.cells:
        if tech.fin_pitch and not cell.name.startswith("ring_iso_"):
            continue
        cell.remove(*(p for p in cell.polygons if (p.layer, p.datatype) == (layer, dt)))
    lib.write_gds(str(gds))
    result = verify.lvs(tech, gds, ref, verify.finger_groups(c, tech), c.ports, tmp_path)
    assert not result["clean"] and not result["matched"]


def test_hierarchical_devices_and_external_ports():
    c = circuit.load("flash_3b", "sky130", dict(width=1100, rk=2, slope=10))
    reference.check_instances(c)
    assert len(c.mos) == 14
    assert sum(m.fingers for m in c.mos) == 21
    assert len(c.passives) == 15
    assert set(c.ports) == {"VDD", "VSS"} | {f"{stem}{n}{tail}" for n in range(1, 8)
                                           for stem, tail in (("R", ""), ("T", ""), ("XC", "_RAW"))}
    assert "Xc7.Ecomp" in c.left_out
    c.mos[0] = replace(c.mos[0], fingers=3)
    with pytest.raises(ValueError, match="disagree"):
        reference.check_instances(c)


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_gate_dimensions(tech):
    sizes = (1, 5, 12) if tech.fin_pitch else (600, 1800, 3000)
    for kind, width, fingers in zip(("nmos", "pmos", "nmos"), sizes, (1, 3, 32)):
        cell = mos.transistor(tech, kind, width, fingers)
        assert cell.pins["D"].y < cell.pins["S"].y < cell.pins["G"].y
        masks = to_gdstk(cell, {})
        layers = [masks.get_polygons(layer=layer, datatype=dtype)
                  for layer, dtype in (tech.layers["diff"], tech.layers["poly"])]
        gates = gdstk.boolean(*layers, "and", precision=.001)
        assert len(gates) == fingers
        for gate in gates:
            (x0, y0), (x1, y1) = gate.bounding_box()
            assert round((x1 - x0) * 1000) == tech.length
            assert round((y1 - y0) * 1000) == width * (tech.fin_pitch or 1)


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
@pytest.mark.parametrize("aspect", [1/8, 1, 6])
def test_capacitor_ranges_and_plate_access(tech, aspect):
    for ff in (2, 5, 10, 16, 25, 50, 64, 100, 1000, 20000, 160000):
        value = ff * 1e-15
        parts = passives.capacitors(tech, value, aspect)
        assert sum(p.info["drawn"] for p in parts) == pytest.approx(value, rel=.01, abs=0)
        for cell in parts:
            if cell.info["style"] != "CMIM":
                continue
            assert cell.info["units"] * cell.info["width"] * cell.info["length"] <= tech.mim["sheet"]
            a, b = cell.pins["A"].slots, cell.pins["B"].slots
            assert a and b and set(a).isdisjoint(b)
            unit, x, _, nx, _, dx, _ = cell.arrays[0]
            right = x + (nx - 1) * dx + unit.bounds()[2]
            assert all(x + 200 <= tech.pitch + s * tech.slot <= right - 200 for s in a + b)


def test_gf180_power_grid_link(tmp_path):
    c = circuit.load("sys_powergate_header_8", GF180.name, dict(width=1000, mir=1000, rk=2))
    reference.check_instances(c)
    path = tmp_path / "power.gds"
    info = layout.write_gds(c, GF180, path)
    parameters.check_readback(c, GF180, path, info)
    link, = (i for i in info["instances"] if i["name"] == "RGRID0")
    assert link["nominal"] == 20 and link["strips"] == 1
    assert link["drawn"] == pytest.approx(20, rel=0.01)
    cell = passives.resistor(GF180, 20)
    assert cell.pins["A"].y0 > 0 > cell.pins["B"].y1
    if verify.available():
        ref = reference.spice(c.topology, c.sizes, c.ports, GF180.length / 1000)
        assert verify.drc(GF180, path, tmp_path)["clean"]
        assert verify.lvs(GF180, path, ref, verify.finger_groups(c, GF180), c.ports, tmp_path)["clean"]


def test_short_gf180_resistors_clear_minimum_salicide_block_area():
    # 900 ohm degeneration resistors occur at rtk=4.5 in degenerated_chain.
    for aspect in (0.25, 1, 4):
        cell = passives.resistor(GF180, 900, aspect)
        assert cell.info["drawn"] == pytest.approx(900, rel=.01)
        sab, = to_gdstk(cell, {}).get_polygons(layer=GF180.layers["sab"][0], datatype=GF180.layers["sab"][1])
        assert sab.area() >= 2


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_shared_tracks_and_matched_passives(tech):
    c = circuit.load("flash_3b", tech.name, dict(width=3 if tech.fin_pitch else 1100, rk=2, slope=10))
    rows, channel = layout.plan(c, tech)
    west = min(r.left for r in rows)
    east = max(r.right for r in rows)
    assert channel.tracks < len(channel.trunks)
    assert set(channel.labels) == set(c.ports)
    assert {x for x, _ in channel.labels.values()} == {west + tech.riser_end, east - tech.riser_end}
    for net, (x, y) in channel.labels.items():
        left, right, centre, _ = channel.trunks[net]
        assert y == centre and left < x < right
    spans = sorted((y, left, right) for left, right, y, _ in channel.trunks.values())
    for (y, _, right), (ny, left, _) in zip(spans, spans[1:]):
        if y == ny:
            assert left - right >= tech.space
    for kind in ("R", "C"):
        cells = [cell for row in rows for _, cell, _, _ in row.cells if cell.info.get("kind") == kind]
        assert len(cells) == (8 if kind == "R" else 7)
        assert len({cell.name for cell in cells}) == 1


def test_matched_phase_order_and_converter_area(tmp_path):
    c = circuit.load("interleaved_2to1", GF180.name, dict(flypf=4.5, outpf=10, width=3400))
    result = layout.write_gds(c, GF180, tmp_path / "interleaved.gds")
    caps = [i for i in result["instances"] if i["name"] in {"CF", "CF2"}]
    assert [i["name"] for i in caps] == ["CF", "CF2"]
    assert caps[0]["cell"] == caps[1]["cell"]
    # The previous two-row layout measured 17,164 um² at this exact sizing.
    assert result["area_um2"] < 11_000


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_riser_columns_and_grid(tech, tmp_path):
    sizes = dict(highw=12, loww=1) if tech.fin_pitch else dict(highw=3000, loww=600)
    c = circuit.load("cmos_driver", tech.name, sizes)
    reference.check_instances(c)
    assert len(c.mos) == 6 and not c.passives
    assert sum(m.fingers for m in c.mos) == 80
    rows, channel = layout.plan(c, tech)
    xs = [x for row in rows for _, x, _, _ in row.pins]
    assert len(set(xs)) == len(xs)
    assert all(b - a >= tech.pitch for a, b in zip(sorted(xs), sorted(xs)[1:]))
    for index, row in enumerate(rows):
        if tech.fin_pitch:
            assert row.rail is None
            body = row.cells[0][0].removesuffix("_TAP")
            assert channel.trunks[body][3] == 2 * tech.trunk
            assert sum(i == index and via for i, _, _, via in channel.pins[body]) >= 2
            continue
        net, edge, _ = row.rail
        _, _, y, width = channel.trunks[net]
        assert width == 2 * tech.trunk
        assert (channel.height - y if index else y) - width // 2 == edge
    path = tmp_path / "test.gds"
    layout.write_gds(c, tech, path)
    lib = gdstk.read_gds(str(path))
    assert lib.precision == 1e-9
    top, = lib.top_level()
    assert {label.text for label in top.labels} == set(c.ports)
    assert all(round(x * 1000) % tech.grid == 0 for p in top.get_polygons() for x in p.points.flat)


@pytest.mark.skipif(not verify.available(), reason="requires the KLayout executable")
@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_shared_lvs_deck(tech, tmp_path):
    """Exercise each layer map, MOS extraction and the R and C models in KLayout."""
    c = circuit.load("dual_stage", tech.name, dict(width=4 if tech.fin_pitch else 2000, rtk=8, rlk=16))
    gds = tmp_path / "dual_stage.gds"
    layout.write_gds(c, tech, gds)
    schematic = reference.spice(c.topology, c.sizes, c.ports, tech.length / 1000, fin_pitch_nm=tech.fin_pitch)
    result = verify.lvs(tech, gds, schematic, verify.finger_groups(c, tech), c.ports, tmp_path)
    assert result["clean"], result
    assert not list(tmp_path.glob("*.lvs"))


def test_reports_cannot_be_reused_on_no_output(tmp_path, monkeypatch):
    for file in ("drc.lyrdb", "lvs.lvsdb", "extracted.cir"):
        (tmp_path / file).write_text("stale output")
    monkeypatch.setattr(verify, "KLAYOUT", "/bin/true")
    gds = tmp_path / "missing.gds"
    drc = verify.drc(SKY130, gds, tmp_path)
    lvs = verify.lvs(SKY130, gds, "", [], [], tmp_path)
    assert drc["error"] and not drc["clean"]
    assert lvs["error"] and not lvs["clean"]


@pytest.mark.parametrize("problem", ["wrong top", "partial rules"])
def test_reject_incomplete_or_unrelated_drc_report(tmp_path, monkeypatch, problem):
    path = tmp_path / "test.gds"
    c = circuit.load("ota_5t", SKY130.name, next(parameters.combinations("ota_5t", SKY130.name)))
    layout.write_gds(c, SKY130, path)

    def fake_run(*args, report, **kwargs):
        root = ET.Element("report-database")
        ET.SubElement(root, "top-cell").text = "OTHER" if problem == "wrong top" else "OTA_5T"
        categories = ET.SubElement(root, "categories")
        rules = set(verify.REQUIRED_RULES[SKY130.name])
        if problem != "partial rules":
            rules.update(str(i) for i in range(verify.RULE_COUNTS[SKY130.name] - len(rules)))
        for rule in rules:
            ET.SubElement(ET.SubElement(categories, "category"), "name").text = rule
        ET.SubElement(root, "items")
        ET.ElementTree(root).write(report)

    monkeypatch.setattr(verify, "_klayout", fake_run)
    result = verify.drc(SKY130, path, tmp_path)
    assert not result["clean"]
    assert ("top cell" if problem == "wrong top" else "DRC rules") in result["error"]


def test_lvs_match_with_database_errors_requires_a_clean_retry(tmp_path, monkeypatch):
    def fake_run(script, log, timeout, *, db, ext, **kwargs):
        log.write_text('RESULT {"matched":true,"unknown_resistors":0,"pins":["P","N"],"fingers":[]}\n')
        ext.write_text(".SUBCKT CELL P N\n.ENDS CELL\n")
        error = "M(E B('Explicit net pairing error'))" if script == verify.LVS_DECK else ""
        db.write_text(f"#%lvsdb-klayout\nX(CELL CELL 1 {error})\n")

    monkeypatch.setattr(verify, "_klayout", fake_run)
    ref = ".SUBCKT CELL P N\nR1 P X 1000 RES\nR2 X N 1010 RES\n.ENDS CELL\n"
    result = verify.lvs(SKY130, tmp_path / "cell.gds", ref, [], ["P", "N"], tmp_path)
    assert result["clean"] and result["resistor_tolerance"] == .005
    assert "M(E " in (tmp_path / "initial/lvs.lvsdb").read_text()
    assert "M(E " not in (tmp_path / "lvs.lvsdb").read_text()
    # A network without close resistance values must fail on the original error.
    result = verify.lvs(SKY130, tmp_path / "cell.gds", ref.replace("1010", "2000"), [], ["P", "N"], tmp_path)
    assert not result["clean"] and result["reasons"] == ["LVS database errors"]


@pytest.mark.parametrize("fault", ["missing database", "wrong cell", "truncated netlist", "null field"])
def test_lvs_rejects_incomplete_evidence_even_on_match(tmp_path, fault):
    sch, db, ext = (tmp_path / n for n in ("reference.cir", "lvs.lvsdb", "extracted.cir"))
    sch.write_text(".SUBCKT CELL P N\n.ENDS CELL\n")
    if fault != "missing database":
        top = "OTHER" if fault == "wrong cell" else "CELL"
        db.write_text(f"#%lvsdb-klayout\nX({top} {top} 1)\n")
    ext.write_text(".SUBCKT CELL P N\n" if fault == "truncated netlist" else sch.read_text())
    payload = dict(matched=True, unknown_resistors=None if fault == "null field" else 0, pins=["P", "N"], fingers=[])
    result = verify.read_result(json.dumps(payload), [], ["P", "N"], sch, db, ext)
    assert not result["clean"] and result["error"] and not verify.retryable_mismatch(result)
