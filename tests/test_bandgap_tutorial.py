"""Keep the tutorial commands, confirmed masks and electrical results in agreement."""

import csv
import json
from pathlib import Path

from anakim_layout import build, circuit, plans
from examples.bandgap import DESIGN, PINS


def test_bandgap_example_replays_the_published_edit(tmp_path):
    docs = Path(__file__).resolve().parents[1] / "docs/agents"
    plan = plans.read(docs / "bandgap-plan.json")
    assert plan["inputs"]["design_id"] == DESIGN
    design = circuit.Design("phase1", "bandgap", "emitter_ballast", "sky130", DESIGN, plan["inputs"]["sizes"])
    base = build._generate(design, tmp_path / "start", True, True).record
    edit = build._generate(design, tmp_path / "replay", True, plan["inputs"]["short_wires"], replay=plan).record
    assert base["ports_nm"] == edit["ports_nm"] and set(base["ports_nm"]) == set(PINS)
    assert base["bounds_um"] == edit["bounds_um"] and base["area_um2"] == edit["area_um2"] == 1549.576
    assert (base["routing_length_nm"], edit["routing_length_nm"]) == (152615, 150215)
    assert [r["name"] for r in edit["instances"] if r["cell"].startswith("pmos")] == ["1", "2", "3"]

    html = (docs / "bandgap.html").read_text()
    data = json.loads(html.split("const data=", 1)[1].split(";\n", 1)[0])
    assert data["candidate"] == edit["gds_sha256"] and data["parent"] == base["gds_sha256"]
    assert data["physical"] == data["simulation"] == "pass" and not data["trace"]["issues"]
    assert set(data["locks"]["ports"]) == set(PINS)
    assert all(p["before"] == p["after"] for p in data["movement"]["ports"].values())
    assert data["rc"]["extractor"] == "magic"
    assert set(data["nets"]["OUT"]["samples"]) == {"TT", "SS", "FF"}
    with (docs / "bandgap.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 9
    for corner in ("TT", "SS", "FF"):
        a, b, confirmed = [r for r in rows if r["corner"] == corner]
        assert a["gds_sha256"] == base["gds_sha256"] and b["gds_sha256"] == edit["gds_sha256"]
        assert a["condition_id"] == b["condition_id"] and a["pre_ref_v"] == b["pre_ref_v"]
        assert dict(b, attempt="confirmed") == confirmed
        for row in (a, b):
            assert float(row["post_ref_v"]) >= .27 and float(row["post_supply_power_w"]) <= 75e-6
            assert int(row["wire_r"]) and int(row["wire_c"])
