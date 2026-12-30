"""Negative controls for the KLayout decks, run outside the deliverable GDS directories."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import gdstk

from anakim_layout import circuit, layout, reference
from . import klayout as verify
from anakim_layout.tech import Tech


def _bad_geometry(tech: Tech, path: Path):
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    cell = lib.new_cell("TEST_ERRORS")

    def box(name, x, y, w, h):
        layer, dtype = tech.layers[name] if isinstance(name, str) else name
        cell.add(gdstk.rectangle((x, y), (x + w, y + h), layer=layer, datatype=dtype))

    box("met2", 0, 0, .05, 2)               # narrow
    box("met2", 3, 0, 1, 1)
    box("met2", 4.06, 0, 1, 1)              # 60 nm space
    box("met2", 7.001, 0, 1, 1)             # off grid
    box("met2", 10, 0, 1, 1)
    box("met3", 9.5, -.5, 2, 2)
    size = tech.cut["via2"][0] / 1000
    box("via2", 10.005, .005 if tech.name == "freepdk45" else .3, size, size)
    if tech.name == "sky130":
        box((65, 44), 14, 0, .27, .27)      # insufficient tap enclosure
        box("contact", 14.05, .05, .17, .17)
        box("met1", 13.9, -.1, .47, .47)
        box("mimtop", 20, 0, 3, 3)
        box("met4", 19.95, -.05, 3.1, 3.1)  # insufficient bottom plate enclosure
    elif tech.name == "icsprout55":
        box("diff", 14, 0, .065, .2)
        box("nwell", 15, 0, 1, 1)           # no well contact
        box("poly", 17, 0, .05, .5)
        box("contact", 18, 0, .09, .09)     # unlanded CT
        box("polyres", 19, 0, .8, .8)       # resistor and plate markers without devices
        box(tech.marker, 21, 0, 2, 2)
        box("via2", 24, 0, .09, .09)        # no landing on either routing layer
    elif tech.name == "freepdk45":
        box("nwell", 14, 0, 1, 1)
        box("pwell", 14.5, 0, 1, 1)         # overlapping banks without VTG
        box("diff", 17, 0, .2, .2)          # missing well and implant
        box("contact", 17.05, .05, .06, .06)
        box(tech.marker, 20, 0, 1, 1)       # missing plates
        box("polyres", 23, 0, 1, 1)         # missing strip
        box("met2", 26, 0, 5, 5)
        box("met2", 32, 0, .13, 5)          # insufficient spacing to a wide plate
        box("poly", 34, 0, .04, 1)          # below minimum poly width
    elif tech.fin_pitch:
        box("fin", 14, 0, .108, .006)
        box("poly", 15, 0, .019, .12)
        box("diff", 16, 0, .1, .025)
        box("sdt", 17, 0, .022, .054)
        box("met2", 18, 0, .016, .12)
        box("via2", 19, 0, .018, .018)      # missing both landings
        box("lvt", 20, 0, .2, .2)          # only RVT is released
        box("met1res", 21, 0, .1, .1)
        box(tech.marker, 22, 0, .1, .1)
    lib.write_gds(str(path))


def channel_fault(lib, tech, fault):
    """Apply one channel fault to a private copy of the dual-stage control."""
    top = lib.top_level()[0]
    pins = {label.text: label for label in top.labels}
    x, y = pins["IP"].origin
    if fault == "open":
        # Only remove IP vias. Disjoint nets can share this track.
        trunk, = [p for p in top.polygons if (p.layer, p.datatype) == tech.layers["met2"]
                  and p.contain((x, y))]
        top.remove(*[p for p in top.polygons if (p.layer, p.datatype) == tech.layers["via2"]
                     and trunk.contain(tuple(p.points.mean(axis=0)))])
    elif fault == "short":
        # Cross under intervening tracks so only the two inputs short.
        x2, y2 = pins["IM"].origin
        layer, dtype = tech.layers["via1"]
        half = tech.cut["via1"][0] / 2000
        for px, py in ((x, y), (x2, y2)):
            top.add(gdstk.rectangle((px - half, py - half), (px + half, py + half),
                                     layer=layer, datatype=dtype))
        layer, dtype = tech.layers["met1"]
        top.add(gdstk.rectangle((min(x, x2) - .1, y - .1), (max(x, x2) + .1, y + .1),
                                 layer=layer, datatype=dtype))
        top.add(gdstk.rectangle((x2 - .1, min(y, y2) - .1), (x2 + .1, max(y, y2) + .1),
                                 layer=layer, datatype=dtype))
    elif fault == "swapped_inputs":
        pins["IP"].text, pins["IM"].text = "IM", "IP"
    else:
        raise ValueError("unknown channel fault")


def check(tech: Tech) -> dict:
    """Check that each introduced fault fails for the expected reason, including equal-total-width fingers."""
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        bad = work / "bad.gds"
        _bad_geometry(tech, bad)
        result = verify.drc(tech, bad, work)
        required = verify.REQUIRED_RULES[tech.name]
        if tech.name == "gf180mcu":
            required = {"M2.1", "M2.2a", "V2.3b", "metal2_OFFGRID"}
        if result["error"] or not required.issubset(result["violations"]):
            raise RuntimeError(f"{tech.name} DRC control failed: {result}")
        checks = {"drc": result["violations"], "lvs": {}}
        # This fixture has two pairs of inputs and both passive types.
        width = 4 if tech.fin_pitch else 2000
        c = circuit.load("dual_stage", tech.name, dict(width=width, rtk=8, rlk=16))
        good = work / "good.gds"
        layout.write_gds(c, tech, good)
        ref = reference.spice(c.topology, c.sizes, c.ports, tech.length / 1000, fin_pitch_nm=tech.fin_pitch)
        fingers = verify.finger_groups(c, tech)

        def compare(name, gds):
            res = verify.lvs(tech, gds, ref, fingers, c.ports, work)
            if res["error"] or res["clean"] != (name == "original"):
                raise RuntimeError(f"{tech.name} LVS control {name} failed: {res}")
            if name == "fingers" and (not res["matched"] or "finger widths or counts differ" not in res["reasons"]):
                raise RuntimeError(f"{tech.name} equal-width finger control failed: {res}")
            checks["lvs"][name] = res["reasons"]

        compare("original", good)
        for fault in ("open", "short", "swapped_inputs"):
            lib = gdstk.read_gds(str(good))
            channel_fault(lib, tech, fault)
            lib.write_gds(str(bad))
            compare(fault, bad)
        if tech.fin_pitch:
            lib = gdstk.read_gds(str(good))
            device = next(cell for cell in lib.cells if cell.name.startswith("nmos_"))
            device.remove(next(p for p in device.polygons if (p.layer, p.datatype) == tech.layers["fin"]))
            lib.write_gds(str(bad))
            compare("missing_fin", bad)
        for name, size, count in (("width", 3 if tech.fin_pitch else 1600, 1), ("fingers", width // 2, 2)):
            mos = [replace(c.mos[0], width=size, fingers=count), *c.mos[1:]]
            layout.write_gds(replace(c, mos=mos), tech, bad)
            compare(name, bad)
        # Move one NMOS from the substrate into a source-tied p-well.
        mos = [replace(c.mos[0], b=c.mos[0].s), *c.mos[1:]]
        layout.write_gds(replace(c, mos=mos), tech, bad)
        compare("body", bad)
        if checks["lvs"]["body"] != ["netlists differ"]:
            raise RuntimeError(f"{tech.name} failed to distinguish the isolated body")
        for kind in ("R", "C"):
            parts = [replace(p, value=p.value * 1.25) if p.kind == kind else p for p in c.passives]
            layout.write_gds(replace(c, passives=parts), tech, bad)
            compare(kind, bad)
        return checks
