"""Geometry and waveform grounding across actual candidate artifacts."""

from base64 import b64decode
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from xml.etree import ElementTree as ET

import gdstk
import pytest

from anakim_layout import circuit, layout, placement, plans, reference
from anakim_layout.agents import media
from anakim_layout.tech import GF180, SKY130
from anakim_layout.verification import klayout


CROP = dict(viewport_nm=[29700, -820, 32700, 1280], layers=["met2", "met3", "via2"], width_px=600)


def frame(root, tech, c, selected, name):
    path = root / name / "block.gds"
    path.parent.mkdir()
    geom = layout.emit_gds(c, tech, path, selected)
    inputs = dict(pdk=tech.name, topology=c.topology, sizes=c.sizes)
    plan = plans.snapshot(c, selected, inputs, sha256(path.read_bytes()).hexdigest())
    # A persisted plan's dictionaries need not follow the channel drawing order.
    return media.Frame(name, path, tech, json.loads(json.dumps(plan, sort_keys=True)), geom)


@pytest.fixture(scope="module")
def mux(tmp_path_factory):
    root = tmp_path_factory.mktemp("mux-media")
    c = circuit.load("tg_mux", "sky130", dict(cpf=.05, rlk=640, rsk=3.2, width=1800))
    parent = placement.select_plan(c, SKY130, short_wires=True)
    spec = plans.recipe(c, parent)
    spec["mim_bottom"]["CO"] = "VSS"
    child = plans.realize(c, SKY130, spec)
    return frame(root, SKY130, c, parent, "before"), frame(root, SKY130, c, child, "after")


def check_image(item):
    svg = ET.fromstring(item["data"])
    assert item["mime"] == "image/svg+xml"
    assert json.loads(svg.find("{*}metadata").text) == {k: v for k, v in item.items() if k != "data"}
    return svg


def test_channel_crossing_and_projected_shapes(mux):
    before, after = mux
    images = ["crop", "section_x", "section_y", "stack_3d"]
    point = [30800, 305]
    old = media.inspect(before, views=images, point_nm=point, **CROP)
    new = media.inspect(after, views=images, point_nm=point, net="OUT", **CROP)
    assert {s["layer"]: s["net"] for s in old["hits"]} == dict(met2="OUT", met3="OUT", via2="OUT")
    assert {s["layer"]: s["net"] for s in new["hits"]} == dict(met2="OUT", met3="VSS")
    assert new["net"]["via_count"] == sum(len(r["via_y_nm"]) for r in new["net"]["risers"])
    assert new["net"]["parallel"][0]["overlap_nm"] > 0
    for response, f, center in ((old, before, 305), (new, after, 890)):
        crop, column, row, stack = response["attachments"]
        for item in response["attachments"]:
            check_image(item)
            assert item["gds_sha256"] == f.plan["gds_sha256"]
        assert column["camera"]["at_nm"] == 30800 and row["camera"]["at_nm"] == 305
        cut, = [r for r in column["objects"] if r["layer"] == "via2" and "net" in r]
        assert cut["intervals_nm"] == [[center-75, center+75]]
        assert stack["layers"] == ["met2", "via2", "met3"]
        assert stack["vertical"] == "schematic"
        assert cut["id"] in {o["id"] for o in stack["objects"]}
        assert f'id="{cut["id"]}"' in crop["data"]


def test_probe_verified_lvs_database(mux):
    pytest.importorskip("klayout.db")
    _, after = mux
    c = circuit.load("tg_mux", "sky130", after.plan["inputs"]["sizes"])
    ref = reference.spice(c.topology, c.sizes, c.ports, SKY130.length / 1000)
    check = klayout.lvs(SKY130, after.gds, ref, klayout.finger_groups(c, SKY130), c.ports, after.gds.parent)
    assert check["clean"]
    snapshot = replace(after, geometry=dict(after.geometry, lvs=check))
    result = media.inspect(snapshot, point_nm=[30800, 305], views=[])
    assert {s["layer"]: s["extracted_net"] for s in result["hits"]} == dict(met2="OUT", met3="VSS")
    assert result["lvs_sha256"] == sha256(after.gds.with_name("lvs.lvsdb").read_bytes()).hexdigest()


def test_visual_selection_and_stale_metadata(mux):
    before, after = mux
    image, = media.inspect(before, **CROP)["attachments"]
    pixel = [220, 195]
    point = media.inspect(before, pixel=pixel, stored=image, views=[])
    assert point["point_nm"] == [30800, 305]
    selection = media.inspect(before, pixel=[219, 194, 221, 196], stored=image)
    assert selection["region_nm"] == [30795, 300, 30805, 310]
    assert len({s["id"] for s in selection["hits"]}) == len(point["hits"]) == 3
    assert {s["id"] for s in selection["hits"]} == {s["id"] for s in point["hits"]}
    with pytest.raises(ValueError, match="stale"):
        media.inspect(after, pixel=pixel, stored=image)
    with pytest.raises(ValueError, match="stale"):
        media.inspect(before, pixel=pixel, stored=dict(image, pixel_to_nm=[[1, 0, 0], [0, 1, 0]]))
    with pytest.raises(ValueError, match="outside"):
        media.inspect(before, pixel=[601, 0], stored=image)
    with pytest.raises(ValueError, match="ambiguous or unmatched"):
        changed = deepcopy(before.plan)
        changed["routing"]["trunks_nm"]["OUT"][2] += 1
        media.inspect(replace(before, plan=changed))
    with pytest.raises(ValueError, match="unknown group"):
        media.inspect(before, group="invented")
    marker = media.inspect(before, marker_nm=[30725, 230, 30875, 380])
    assert any(s["layer"] == "via2" and s["bbox_gap_nm"] == 0 for s in marker["nearby"])
    assert marker["attachments"][0]["kind"] == "marker"


def test_aligned_boolean_delta_and_keyframes(mux):
    before, after = mux
    plan = deepcopy(after.plan)
    plan["inputs"].update(short_wires=True, refine_wires=True)
    pair = media.compare(before, replace(after, plan=plan), **CROP)
    assert pair["changed_bindings"]["mim_bottom"] == {"CO": ["OUT", "VSS"]}
    assert pair["layer_changes"]["met3"]["reassigned_nm2"] > 0
    assert pair["layer_changes"]["via2"] == dict(added_nm2=45000, removed_nm2=45000, reassigned_nm2=0)
    assert {i["kind"] for i in pair["attachments"]} == {"crop", "mask_delta"}
    for image in pair["attachments"]:
        check_image(image)
        assert image["pixel_to_nm"] == [[5, 0, 29700], [0, -5, 1280]]
    movie = media.branch(mux, [None, dict(action="set_mim_bottom", net="VSS")], **CROP)
    svg = check_image(movie["attachments"][0])
    for i, (source, node, index) in enumerate(zip(mux, svg.findall(".//{*}image"), movie["frames"], strict=True)):
        keyframe = b64decode(node.get("href").split(",")[1])
        meta = json.loads(ET.fromstring(keyframe).find("{*}metadata").text)
        assert index["frame"] == i and index["candidate"] == source.candidate == meta["candidate"]
        assert index["gds_sha256"] == sha256(source.gds.read_bytes()).hexdigest() == meta["gds_sha256"]
        assert index["svg_sha256"] == sha256(keyframe).hexdigest()
        assert meta["id"] == index["view_id"] and meta["viewport_nm"] == CROP["viewport_nm"]
    with pytest.raises(ValueError, match="different design"):
        wrong = deepcopy(after.plan)
        wrong["inputs"]["sizes"]["cpf"] = .1
        media.compare(before, replace(after, plan=wrong))


def test_mirror_and_centroid_overlays(tmp_path):
    c = circuit.load("ota_5t", "sky130", dict(inp=3000, minp=8, mir=600, mmir=1, tail=600, mtail=1))
    f = frame(tmp_path, SKY130, c, placement.select_plan(c, SKY130), "abba")
    data = media.inspect(f)
    abba, = [p for g in data["groups"] for p in g["axes"] if p.get("pattern") == "ABBA"]
    assert f'M{abba["axis_nm"]} ' in data["attachments"][0]["data"]
    group, = [g["id"] for g in data["groups"] if abba in g["axes"]]
    selected = media.inspect(f, group=group)
    pair, = [p for p in selected["pairs"] if p.get("pattern") == "ABBA"]
    assert pair["centroids_nm"][pair["left"]] == pair["centroids_nm"][pair["right"]]
    assert pair["centroids_nm"][pair["left"]][0] == abba["axis_nm"]
    assert {len(v) for v in pair["gate_centers_nm"].values()} == {8}
    assert set(pair["channel_xor_nm2"]) == {"met2", "via2", "met3"}
    assert set(selected["attachments"][0]["gate_colors"]) == {pair["left"], pair["right"]}
    check_image(selected["attachments"][0])
    i = next(i for i, e in enumerate(f.geometry["instances"]) if e["rotation_deg"] == 180)
    top, = gdstk.read_gds(f.gds, unit=1e-9).top_level()
    shape = top.references[i].get_polygons()[0]
    point = shape.points.mean(axis=0).round().astype(int).tolist()
    hits = media.inspect(f, point_nm=point, views=[])["hits"]
    member = f.geometry["instances"][i]["name"]
    assert any(h.get("member") == member and h["instance_index"] == i for h in hits)


def test_large_flash_overview_and_local_readback(tmp_path):
    c = circuit.load("flash_preamp_6b", GF180.name, dict(mir=600, rk=2, width=600))
    f = frame(tmp_path, GF180, c, placement.select_plan(c, GF180), "flash")
    data = media.inspect(f)
    overview, = data["attachments"]
    assert f.plan["placement"]["array"] and len(f.geometry["instances"]) > 500
    assert overview["scope"] == "top_cell_polygons"
    group = data["groups"][0]
    tile = media.inspect(f, group=group["id"])
    assert tile["groups"] == [group]
    assert "ref0-" in tile["attachments"][0]["data"]


def test_nonuniform_traces_and_solver_mismatch(tmp_path):
    records = []
    for key, samples in (("a", "0 0\n1e-9 1\n2e-9 2\n"), ("b", "0 1\n.5e-9 1.5\n1.5e-9 2.5\n2e-9 3\n")):
        directory = tmp_path / key
        post = directory / "post"
        post.mkdir(parents=True)
        (post / "functional.cir").write_text("tran 1n 2n 0 1n\nlet trace0 = v(out)\n")
        (post / "traces.dat").write_text(samples)
        metadata = dict(pdk="sky130", topology="tg_mux", model_revision="r1", temperature_c="125", vdd_v="1.8",
                        gds_sha256=key*64, corner="SS", design_id="pilot", condition_id="same")
        (directory / "result.json").write_text(json.dumps(metadata))
        trace = dict(path="post/traces.dat", side="post", probes=["v(out)"], windows={}, max_step_s=1e-9,
                     sha256=sha256(samples.encode()).hexdigest(), condition_id="same")
        (directory / "traces.json").write_text(json.dumps([trace]))
        records.append(directory)
    plot = media.waveform(*records, probe="OUT", window_ns=[.25, 1.75])
    assert plot["mean_delta"] == pytest.approx(1)
    check_image(plot["attachments"][0])
    with pytest.raises(ValueError, match="inside both traces"):
        media.waveform(*records, window_ns=[0, 3])
    (directory / "result.json").write_text(json.dumps(dict(metadata, corner="TT")))
    with pytest.raises(ValueError, match="incomparable"):
        media.waveform(*records)
    (post / "traces.dat").write_text(samples + "3e-9 2\n")
    with pytest.raises(ValueError, match="stale trace"):
        media.waveform(*records)


def test_printed_ota_traces_require_matching_extractor_and_probe_index(tmp_path):
    paths = [tmp_path / side for side in ("a", "b")]
    for directory, extractor in zip(paths, ("starrc", "quantus")):
        post = directory / "post"
        post.mkdir(parents=True)
        (post / "pulse.sp").write_text(".tran 0.1n 3n\n.print tran v(out)\n")
        table = post / "pulse.dat"
        table.write_text("0 .6\n1e-10 .61\n")
        report = dict(pdk="icsprout55", topology="ota_5t", model_revision="r", simulator="hspice",
                      extractor=extractor, gds_sha256="a"*64, corner="TT", condition_id="t",
                      design_id="test", temperature_c="25", vdd_v="1.2")
        (directory / "result.json").write_text(json.dumps(report))
        index = dict(side="post", path="post/pulse.dat", axis="time_s", probes=["v(out)"], windows={},
                     max_step_s=1e-10, condition_id="t", sha256=sha256(table.read_bytes()).hexdigest())
        (directory / "traces.json").write_text(json.dumps([index]))
    with pytest.raises(ValueError, match="incomparable"):
        media.waveform(*paths)
    (paths[1] / "result.json").write_text(json.dumps(dict(report, extractor="starrc")))
    assert media.waveform(*paths)["mean_delta"] == 0
    (paths[1] / "traces.json").unlink()
    with pytest.raises(ValueError, match="metadata"):
        media.waveform(*paths)
