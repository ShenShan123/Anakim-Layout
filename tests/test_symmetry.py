"""Check pair selection, physical reflection and deliberate asymmetric edits."""

from dataclasses import replace
from math import pi

import gdstk
import pytest

from anakim_layout import circuit, layout
from anakim_layout.matching import match
from anakim_layout.tech import TECHS
from anakim_layout.verification import parameters


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
@pytest.mark.parametrize("name, expected", [
    ("ota_5t", [("1", "2", "differential"), ("3", "4", "mirror")]),
    ("source_degenerated", [("1", "2", "differential"), ("RS1", "RS2", "passive")]),
    ("n_latch", [("2", "3", "differential"), ("XREGEN_1", "XREGEN_2", "cross_coupled"),
                 ("XREGEN_3", "XREGEN_4", "matched_load"), ("CP", "CM", "passive")]),
    ("dual_pnp", [("2", "3", "mirror_outputs")]),
    ("git_hd_latch", [("PIN", "MIN", "differential"), ("PPULL", "MPULL", "cross_coupled")]),
])
def test_reflected_cell_masks(tech, name, expected, tmp_path):
    sizes = next(parameters.combinations(name, tech.name, preview=True))
    if name == "ota_5t":
        width = 12 if tech.fin_pitch else 3000
        sizes.update(inp=width, minp=8, mir=width, mmir=3)
    c = circuit.load(name, tech.name, sizes)
    path = tmp_path / "pairs.gds"
    info = layout.write_gds(c, tech, path)
    parameters.check_readback(c, tech, path, info)
    pairs = {(p["left"], p["right"], p["role"]): p["axis_nm"] for p in info["symmetry_pairs"]}
    top, = gdstk.read_gds(str(path)).top_level()
    refs = {i["name"]: ref for i, ref in zip(info["instances"], top.references, strict=True)}
    for key in expected:
        left, right, _ = key
        axis = pairs[key]
        # Flatten both actual references, including arrays and the upper row transform.
        a, b = refs[left].get_polygons(), refs[right].get_polygons()
        assert a and len(a) == len(b)
        for first, second in zip(a, b, strict=True):
            assert (first.layer, first.datatype) == (second.layer, second.datatype)
            for (x, y), (rx, ry) in zip(first.points, second.points, strict=True):
                assert round(x * 1000) < axis
                assert round(x * 1000) + round(rx * 1000) == 2 * axis
                assert round(y * 1000) == round(ry * 1000)
    if name == "n_latch":
        assert pairs[expected[1]] == pairs[expected[2]]


def test_matching_uses_connectivity_and_exact_dimensions():
    c = circuit.load("ota_5t", "sky130", next(parameters.combinations("ota_5t", "sky130")))
    a, b, load, mirror, tail = c.mos
    assert {(p.left, p.right) for p in match([a, load, tail, mirror, b], [])} == {("1", "2"), ("3", "4")}
    for change in (dict(width=2 * b.width), dict(fingers=2), dict(kind="pmos"), dict(b=b.s)):
        assert not match([a, replace(b, **change)], [])
    assert not match([a, replace(b, g=a.g, s="VSS")], [])


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_readback_rejects_disturbed_mirror(tech, tmp_path):
    c = circuit.load("ota_5t", tech.name, next(parameters.combinations("ota_5t", tech.name)))
    path = tmp_path / "ota.gds"
    info = layout.write_gds(c, tech, path)
    lib = gdstk.read_gds(str(path))
    top, = lib.top_level()
    right = next(ref for rec, ref in zip(info["instances"], top.references, strict=True) if rec["name"] == "2")
    with pytest.raises(ValueError, match="unpaired reflected reference"):
        parameters.check_readback(c, tech, path, dict(info, symmetry_pairs=[]))
    right.rotation = 0
    lib.write_gds(str(path))
    with pytest.raises(ValueError, match="wrong transform"):
        parameters.check_readback(c, tech, path, info)
    # Restore the reference but remove just one terminal landing.
    right.rotation = pi
    (x0, y0), (x1, y1) = right.bounding_box()
    via = next(p for p in top.polygons if (p.layer, p.datatype) == tech.layers["via2"]
               and x0 < p.points[:, 0].mean() < x1 and y0 < p.points[:, 1].mean() < y1)
    top.remove(via)
    lib.write_gds(str(path))
    with pytest.raises(ValueError, match="asymmetric .* access"):
        parameters.check_readback(c, tech, path, info)


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
@pytest.mark.parametrize("name", ["ota_5t", "source_degenerated"])
def test_centroid_inputs(tech, name, tmp_path):
    db = pytest.importorskip("klayout.db")
    from benchmarks.compare_align import input_geometry

    sizes = next(parameters.combinations(name, tech.name, preview=True))
    cache = layout.SweepCache()
    for width, nf in parameters.axes(name, tech.name, preview=True)["inp", "minp"]:
        if nf == 1:
            continue
        c = circuit.load(name, tech.name, dict(sizes, inp=width, minp=nf))
        path = tmp_path / f"nf{nf}.gds"
        info = layout.write_gds(c, tech, path, cache=cache)
        parameters.check_readback(c, tech, path, info)
        pair, = (p for p in info["symmetry_pairs"] if p["role"] == "differential")
        lib = db.Layout()
        lib.read(str(path))
        top = lib.top_cell()
        top.flatten(True)
        metrics = input_geometry(lib, top, top.bbox(), tech)
        if nf < 4 or nf % 2:
            assert "pattern" not in pair
            assert metrics["mirror_x"] and metrics["centroid_distance_um"] > 0
            continue
        assert pair["pattern"] == "ABBA"
        assert metrics["centroid_distance_um"] == 0
        assert metrics["ip_cuts"] == metrics["im_cuts"]
        assert metrics["ip_edge_um"] == metrics["im_edge_um"] == 0
        assert metrics["metal_mismatch_pct"] < 2
        other = tmp_path / "uncached.gds"
        layout.write_gds(c, tech, other)
        assert path.read_bytes() == other.read_bytes()


def test_centroid_landing_fault(tmp_path):
    tech = TECHS["sky130"]
    c = circuit.load("ota_5t", tech.name, dict(inp=3000, minp=14, mir=1400, mmir=1, tail=2300, mtail=1))
    path = tmp_path / "cc.gds"
    info = layout.write_gds(c, tech, path)
    lib = gdstk.read_gds(str(path))
    top, = lib.top_level()
    # Remove the same outer drain access on both halves. The shapes are
    # still mirrored, but one of the specified parallel paths is absent.
    half = next(i for i in info["instances"] if i["name"] == "1")
    from anakim_layout.devices.mos import centroid_half
    pin = centroid_half(tech, "nmos", 3000, 14, True).pins["AD"]
    axis = next(p["axis_nm"] for p in info["symmetry_pairs"] if p.get("pattern") == "ABBA")
    x = half["x_nm"] + tech.pitch
    y = half["y_nm"] + (-pin.y if half["mirrored"] else pin.y)
    cuts = [p for p in top.polygons if (p.layer, p.datatype) == tech.layers["via2"]
            and any(p.contain((xx / 1000, y / 1000)) for xx in (x, 2 * axis - x))]
    assert len(cuts) == 2
    top.remove(*cuts)
    lib.write_gds(str(path))
    with pytest.raises(ValueError, match="asymmetric AD access"):
        parameters.check_readback(c, tech, path, info)
