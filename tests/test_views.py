from hashlib import sha256
import json
from math import pi
import xml.etree.ElementTree as ET

import gdstk
import pytest

from anakim_layout import circuit, layout, views
from anakim_layout.tech import GF180, SKY130


@pytest.fixture(scope="module")
def mux(tmp_path_factory):
    path = tmp_path_factory.mktemp("view") / "mux.gds"
    block = circuit.load("tg_mux", "sky130", dict(cpf=.05, rlk=640, rsk=3.2, width=1800))
    layout.write_gds(block, SKY130, path, short_wires=True)
    return path


def test_aligned_crop_matches_gds(mux):
    bounds = [29700, -820, 32700, 1280]
    options = dict(candidate="short", viewport_nm=bounds, layers=["met2", "via2", "met3"], width_px=600)
    crop = views.render(mux, SKY130, **options)
    repeat = views.render(mux, SKY130, **options)
    svg = ET.fromstring(crop.svg)
    assert crop.svg == repeat.svg
    assert crop.metadata == repeat.metadata == json.loads(svg.find("{*}metadata").text)
    assert crop.metadata["gds_sha256"] == sha256(mux.read_bytes()).hexdigest()
    assert crop.metadata["stage"] == "gds_readback"
    assert crop.metadata["pixel_to_nm"] == [[5, 0, 29700], [0, -5, 1280]]
    assert svg.get("viewBox") == "29700 -1280 3000 2100"
    assert svg.find("{*}g").get("transform") == "scale(1 -1)"
    assert crop.nm_to_pixel(30800, 305) == (220, 195)
    assert crop.pixel_to_nm(380, 78) == (31600, 890)
    assert crop.at_pixel(220, 195) == crop.at_nm(30800, 305)
    assert {p["layer"] for p in crop.at_pixel(220, 195)} == {"met2", "via2", "met3"}
    assert {p["layer"] for p in crop.at_pixel(380, 195)} == {"met3"}
    second = crop.at_pixel(380, 78)
    assert {p["layer"] for p in second} == {"met2", "via2", "met3"}
    assert all(p["instance_index"] is None for p in second)
    with pytest.raises(ValueError, match="outside"):
        crop.at_pixel(601, 0)
    coarse = views.render(mux, SKY130, **{**options, "width_px": 17})
    assert coarse.at_pixel(*coarse.nm_to_pixel(30800, 380)) == crop.at_nm(30800, 380)

    # Independently clip the flattened GDS and the polygons in the SVG on
    # each layer. An empty XOR includes the access bars in the capacitor cell.
    top, = gdstk.read_gds(mux, unit=1e-9).top_level()
    window = gdstk.rectangle(bounds[:2], bounds[2:])
    for name in options["layers"]:
        layer, datatype = SKY130.layers[name]
        masks = top.get_polygons(layer=layer, datatype=datatype)
        shapes = [gdstk.Polygon([tuple(map(int, xy.split(","))) for xy in node.get("points").split()])
                  for node in svg.find(f'.//*[@id="{name}"]')]
        delta = gdstk.boolean(masks, shapes, "xor", precision=1)
        assert not gdstk.boolean(delta, window, "and", precision=1)


def test_mirrored_array_keeps_shape_ids_and_polygon_boundaries(tmp_path):
    path = tmp_path / "triangles.gds"
    lib = gdstk.Library()
    top, bank, unit = (lib.new_cell(name) for name in ("TOP", "BANK", "UNIT"))
    layer, datatype = SKY130.layers["met2"]
    unit.add(gdstk.Polygon([(0, 0), (.1, 0), (0, .1)], layer=layer, datatype=datatype))
    bank.add(gdstk.Reference(unit, columns=2, rows=1, spacing=(.2, .2)))
    top.add(gdstk.Reference(bank, (1, -.2), x_reflection=True, rotation=pi))
    lib.write_gds(path)
    full = views.render(path, SKY130)
    assert full.metadata["viewport_nm"] == [700, -200, 1000, -100]
    zoom = views.render(path, SKY130, layers=["met2"], viewport_nm=[600, -300, 920, 0], width_px=101)
    assert zoom.metadata["id"] != full.metadata["id"]
    hit, = zoom.at_nm(750, -150)
    assert hit == full.at_nm(750, -150)[0]
    assert hit["bounds_nm"] == [700, -200, 800, -100]
    assert (hit["instance_index"], hit["cell"]) == (0, "BANK")
    assert hit["id"] != full.at_nm(950, -150)[0]["id"]
    assert zoom.at_nm(730, -130) == []
    assert zoom.at_pixel(*zoom.nm_to_pixel(780, -180)) == [hit]


@pytest.mark.parametrize("options", [
    dict(width_px=False), dict(viewport_nm=[0, 0, 1.5, 10]),
    dict(viewport_nm=[0, 10, 10, 0]), dict(layers=["bogus"]), dict(layers=[]),
])
def test_invalid_view_rejected(mux, options):
    with pytest.raises(ValueError):
        views.render(mux, SKY130, **options)


def test_reject_wrong_process_and_aliased_masks(mux):
    with pytest.raises(ValueError, match="outside gf180mcu"):
        views.render(mux, GF180)
    with pytest.raises(ValueError, match="duplicate GDS layer"):
        views.render(mux, GF180, layers=["diff", "tap"])


def test_cli_reports_exact_hits_and_svg(mux, tmp_path, capsys):
    root = tmp_path / "views"
    views.main([str(mux), "--pdk", "sky130", "--viewport-nm", "29700", "-820", "32700", "1280",
                "--layers", "via2", "--point-nm", "30800", "305", "--point-nm", "30800", "890",
                "--out", str(root)])
    report = json.loads(capsys.readouterr().out)
    assert report == json.loads((root / "view.json").read_text())
    queries = report.pop("queries")
    assert report == json.loads(ET.parse(root / "view.svg").find("{*}metadata").text)
    assert report["candidate"] == report["gds_sha256"]
    cut, = queries[0]["hits"]
    assert cut["bounds_nm"] == [30725, 230, 30875, 380]
    assert queries[1]["hits"] == []
