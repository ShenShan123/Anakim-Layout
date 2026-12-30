"""The archived coverage inventory stays fixed as the adjacent release grows."""

import csv
from hashlib import sha256
import json
from pathlib import Path

import pytest

from anakim_layout import circuit
from anakim_layout.tech import TECHS


@pytest.fixture(scope="session")
def balance55():
    """Additional 55 nm training sizes published after the 70-topology study."""
    path = "configs/spaces/balance55.json"
    for phase in circuit.PHASES:
        manifest = circuit.ANAKIM / "data/releases" / phase / "manifest.json"
        release = json.loads(manifest.read_text())
        if path in release["extension"]["campaigns"]:
            data = (circuit.ANAKIM / path).read_bytes()
            assert sha256(data).hexdigest() == release["benches"][path]
            config = json.loads(data)
            assert config["pdks"] == ["icsprout55"]
            return {name: spec["train"] for name, spec in config["circuits"].items()}
    return {}


@pytest.fixture(scope="session")
def fixed_counts(balance55):
    """Reconstruct the published 7,760 cells before the later training campaigns."""
    counts = {k: n for k, n in circuit.release_cells().items() if k[1] in TECHS}
    for name, added in balance55.items():
        counts[name, "icsprout55"] -= added
        assert counts[name, "icsprout55"] >= 0
    campaigns = set()
    for phase in circuit.PHASES:
        manifest = circuit.ANAKIM / "data/releases" / phase / "manifest.json"
        campaigns.update(json.loads(manifest.read_text())["extension"]["campaigns"])
    for tag in ("functional", "reliability", "strict_switches"):
        path = f"configs/spaces/{tag}.json"
        if path not in campaigns:
            continue
        config = json.loads((circuit.ANAKIM / path).read_text())
        for name, spec in config["circuits"].items():
            pdks = {"icsprout55"} if spec.get("kit_only") else set(config["pdks"]) & TECHS.keys()
            for pdk in pdks:
                counts[name, pdk] -= spec["train"]
                assert counts[name, pdk] >= 0
    return {k: n for k, n in counts.items() if n}


@pytest.fixture(scope="session")
def expanded_cells():
    path = Path(__file__).resolve().parents[1] / "docs/coverage/sizing.csv"
    with path.open() as stream:
        cells = {(r["topology"], r["pdk"]) for r in csv.DictReader(stream)}
    names = {name for name, _ in cells}
    assert len(names) == 1704 and len(cells) == 1906
    assert cells == circuit.selected_cells(names, {"sky130", "gf180mcu"})
    return cells
