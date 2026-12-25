"""Validate a saved full sweep without modifying the deliverables."""

import csv
from hashlib import sha256
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import gdstk
import pytest

from anakim_layout import circuit, layout, reference
from anakim_layout.verification import klayout as verify
from anakim_layout.tech import TECHS


ROOT = Path(__file__).resolve().parents[1] / "layouts"


@pytest.mark.skipif(not (ROOT / "index.csv").is_file(), reason="full layout sweep has not been generated")
def test_all_saved_layouts(tmp_path):
    summary = json.loads((ROOT / "summary.json").read_text())
    with (ROOT / "index.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert summary["clean"] and summary["passed"] == summary["layouts"] == len(rows)
    assert summary["topologies"] == len(circuit.topologies())
    assert len(rows) == len(TECHS) * len(circuit.topologies())
    assert {(r["pdk"], r["topology"]) for r in rows} == {(p, t) for p in TECHS for t in circuit.topologies()}
    assert len({r["design_id"] for r in rows}) == len(rows)
    benches = {phase: json.loads((circuit.ANAKIM / "data/releases" / phase / "manifest.json").read_text())["benches"]
               for phase in circuit.PHASES}
    for pdk in TECHS:
        total = sum(float(r["area_um2"]) for r in rows if r["pdk"] == pdk)
        assert summary["total_area_um2"][pdk] == round(total, 6)
        assert summary["decks"][pdk] == verify.deck_info(TECHS[pdk])
        assert summary["classes_passed"][pdk] == sorted(set(circuit.topologies().values()))
        examples = [r for r in rows if r["pdk"] == pdk and r["representative"] == "True"]
        assert {r["category"] for r in examples} == set(circuit.topologies().values())
        assert all(r["functional_corners"] == "3" for r in examples)
        controls = summary["negative_controls"][pdk]
        assert all(controls["lvs"][k] for k in ("open", "short", "swapped_inputs", "width", "fingers", "R", "C"))
    for row in rows:
        gds = ROOT / row["gds"]
        work = gds.parent
        record = json.loads((ROOT / row["report"]).read_text())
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
        layout.write_gds(c, tech, rebuilt)
        assert rebuilt.read_bytes() == gds.read_bytes(), gds
        assert reference.spice(c.topology, c.sizes, c.ports, tech.length / 1000) == (work / "reference.cir").read_text()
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
