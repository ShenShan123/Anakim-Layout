"""The archived coverage inventory stays fixed as the adjacent release grows."""

import csv
from pathlib import Path

import pytest

from anakim_layout import circuit
from anakim_layout.tech import TECHS


@pytest.fixture(scope="session")
def expanded_cells():
    path = Path(__file__).resolve().parents[1] / "docs/coverage/sizing.csv"
    with path.open() as stream:
        cells = {(r["topology"], r["pdk"]) for r in csv.DictReader(stream)}
    names = {name for name, _ in cells}
    assert len(names) == 1704 and len(cells) == 1906
    assert cells == circuit.selected_cells(names, TECHS)
    return cells
