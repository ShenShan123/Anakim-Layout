import argparse
import ast
import csv
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re

import pytest

from anakim_layout import cli, reference
from anakim_layout.tech import TECHS
from anakim_layout.verification import klayout


def test_tutorial_local_links():
    root = Path(__file__).resolve().parents[1]
    for name in ("README.md", "CHANGELOG.md"):
        for link in re.findall(r"\]\(([^)]+)\)", (root / name).read_text()):
            path = link.partition("#")[0]
            if path and "://" not in path:
                assert (root / path).is_file(), f"{name} links to missing {path}"


def test_independent_schematic_reference():
    # Include imports inside functions, even on paths that need an optional PDK.
    tree = ast.parse(Path(reference.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not node.level
            if (node.module or "").split(".")[0] == "anakim_layout":
                assert node.module == "anakim_layout.circuit"
                assert {n.name for n in node.names} <= {
                    "ANAKIM", "evaluate", "graphs", "left_out_reason", "net_name", "pending_templates"
                }
        elif isinstance(node, ast.Import):
            assert all(n.name.split(".")[0] != "anakim_layout" for n in node.names)


@pytest.mark.parametrize("tech", TECHS.values(), ids=TECHS)
def test_lvs_uses_process_layers_and_passives(tech):
    # Vary the inputs to catch a deck adapter that has copied a nominal value.
    resistor = replace(tech.resistors[0], widths={777: (1.5, 2.5)})
    changed = replace(tech, layers=tech.layers | {"poly": (123, 45)}, resistors=(resistor,),
                      plate=tech.plate | {"area": 4e-15, "edge": 1e-15})
    data = json.loads(klayout._process_data(changed))
    assert data["layers"]["poly"] == [123, 45]
    assert data["resistors"] == {resistor.name: {"777": [1.5, 2.5]}}
    assert data["capacitors"]["CPLT"] == [4e-15, 1e-15]
    if tech.mim:
        assert data["capacitors"]["CMIM"] == [tech.mim["area"], tech.mim["edge"]]


def test_output_isolation(tmp_path, monkeypatch):
    parser = argparse.ArgumentParser()
    monkeypatch.chdir(tmp_path)
    first = cli.output_root(parser, None)
    assert first.parent == tmp_path / "build"
    saved = first / "summary.json"
    saved.write_text("previous result")
    assert cli.output_root(parser, None) != first
    for path in (first, saved):
        with pytest.raises(SystemExit, match="2"):
            cli.output_root(parser, path)
    assert saved.read_text() == "previous result"
    empty = tmp_path / "nested" / "explicit"
    assert cli.output_root(parser, empty) == empty
    assert cli.output_root(parser, empty) == empty


def test_output_cannot_write_through_dataset_link(tmp_path, monkeypatch):
    dataset = tmp_path / "data"
    dataset.mkdir()
    monkeypatch.setattr(cli, "ANAKIM", dataset)
    alias = tmp_path / "alias"
    alias.symlink_to(dataset, target_is_directory=True)
    with pytest.raises(SystemExit, match="2"):
        cli.output_root(argparse.ArgumentParser(), alias / "new")
    assert not list(dataset.iterdir())


def test_change_records():
    from benchmarks.check_changes import required_records

    assert not list(required_records(["tests/test_project.py"]))
    assert list(required_records(["src/anakim_layout/cli.py"])) == ["CHANGELOG.md"]
    assert set(required_records(["src/anakim_layout/verification/decks/sky130.lydrc"])) == {
        "CHANGELOG.md", "licenses/NOTICE.txt"
    }


def test_saved_sweep_evidence():
    root = Path(__file__).resolve().parents[1] / "layouts"
    summary = json.loads((root / "summary.json").read_text())
    with (root / "index.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert summary["clean"] and summary["passed"] == summary["layouts"] == len(rows)
    assert {"sky130", "gf180mcu"} <= {r["pdk"] for r in rows} == set(summary["negative_controls"])
    assert {root / r["report"] for r in rows} == set(root.rglob("result.json"))
    assert {root / r["gds"] for r in rows} == set(root.rglob("*.gds")) - set((root / "batches").rglob("*.gds"))
    for row in rows:
        record = json.loads((root / row["report"]).read_text())
        assert row["passed"] == "True" and record["passed"] and record["drc"]["clean"]
        assert sha256((root / row["gds"]).read_bytes()).hexdigest() == record["gds_sha256"]
        lvs = record["lvs"]
        assert lvs["clean"] and sorted(lvs["pins"]) == sorted(record["ports_nm"])
        assert sum(group[3] for group in lvs["fingers"]) == int(row["fingers"])
