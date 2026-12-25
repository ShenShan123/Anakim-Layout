# Anakim-Layout

Generate hierarchical GDSII from the Anakim phase1 and phase5 releases and verify each block with KLayout. The package includes planar MOS devices, contact arrays and tap rings adapted from gLayout, on-chip passives, a placer, a channel router and the verification decks. It runs without a separate gLayout or ALIGN checkout.

[Layout index](layouts/index.csv) · [Verification summary](layouts/summary.json) · [Class representatives](src/anakim_layout/config/representatives.json) · [Contributor guide](AGENTS.md)

The saved sweep covers **60 topologies in 15 classes** on both SKY130 and GF180MCU. It uses one released sizing per topology and process. Filter the index on `representative=True` for one example per class and process. The inventory comes from `circuits/*/*/dut.sp` and is checked against the release graphs. The `smoke/` simulations and `shared/` testbenches are outside this inventory.

The [parameter sweep](docs/parameters.md) tests 3,782,540 physical combinations, including every released sizing on both processes. See the [per-topology coverage](docs/parameters.csv) for counts and area ranges.

## Compact layouts

All 120 saved layouts passed DRC and LVS. At the same design IDs, their total bounding-box area fell by **41.0%**. See the [area comparison](docs/area.md) for results by class and process.

The placer searches one or two facing rows of guarded MOS banks and passives. It tries different resistor folds, capacitor aspect ratios, MIM array dimensions, row assignments and alignments. Equal-value passives use identical cells. Shorter gate leads and closer spacing reduce the MOS bank dimensions while preserving the released gate length, per-finger width and multiplicity.

The router places labeled ports on either horizontal end of the channel. Disjoint nets can share a track, and a standalone MOS bank can use its tap bar as the supply trunk. The search minimizes the routed bounding-box area among the candidates it evaluates, with shorter wiring breaking ties. The search is bounded and does not prove a global minimum.

The index and each `result.json` give the GDS bounding-box dimensions in `width_nm` and `height_nm`, the area in `area_um2`, the number of horizontal tracks in `routing_tracks` and the gap between rows in `channel_nm`. Check `ports_nm` for the new pin positions.

## Setup

Use Python 3.10 or newer and the KLayout batch executable. The saved run used Python 3.10, gdstk 0.9.62 and KLayout 0.29.12. From the repository root with [uv](https://docs.astral.sh/uv/) installed, run

```bash
uv venv --python 3.10
uv pip install -e '.[test]'
klayout -v
```

The default input is `../Anakim-main` relative to the working directory. Set `ANAKIM_ROOT` to use another checkout containing `circuits/`, `data/releases/phase1/` and `data/releases/phase5/`. Set `KLAYOUT` to select a different executable.

## Generate and verify

```bash
# One topology on one process
.venv/bin/anakim-layout --pdk sky130 --topology ota_5t --out build/ota

# One representative per class on both processes
.venv/bin/anakim-layout --out build/examples

# All topologies on both processes
.venv/bin/anakim-layout --all --jobs 10 --out build/full

# Reproduce a particular release design
.venv/bin/anakim-layout --topology ota_5t --pdk sky130 \
  --design-id 001650c11ca34e0641f80adeb3f7655719bbb1733f6ef54d3f50d64fcf0263d1 --out build/one

# Unit tests and audit of the saved sweep when present
.venv/bin/python -m pytest -q
```

The same CLI is available as `python -m anakim_layout`. Use a separate output directory for each run. The CLI replaces `index.csv` and `summary.json` in that directory and returns a nonzero status on failure.

Without `--design-id`, selection prefers the most functional schematic corners, then sizes suitable for MIM capacitors, then smaller converter arrays. The design ID breaks ties. The `functional_corners` field describes the source simulations. Physical verification alone cannot establish electrical performance.

Each `<pdk>/<class>/<topology>/` directory contains the GDS, reference and extracted netlists, KLayout databases and `result.json`. The record includes the release ID, source and GDS hashes, sizes, ports, placements, drawn passive values, omitted devices and verification results. Coordinates use nanometres except for `bounds_um`.

The run's `summary.json` records the KLayout version, DRC options and SHA-256 hashes of the decks and LVS process data. All blocks share the [Anakim LVS deck](src/anakim_layout/verification/decks/anakim.lvs). The [Python runner](src/anakim_layout/verification/klayout.py) passes the layer map and passive coefficients for the selected process to KLayout at runtime.

## What the checks cover

The physical circuit includes every MOS device and the on-chip resistors and capacitors. Nets shared with external or ideal components become labeled pins. See the [circuit boundaries](docs/scope.md) and [per-instance exclusions](src/anakim_layout/config/scope.json).

- KLayout uses the [packaged DRC decks](src/anakim_layout/verification/decks). GF180MCU uses 5LM, 9K top metal and MIM option B. SKY130 enables FEOL, BEOL and grid checks, uses the metal 3 capacitor stack, and applies the tap enclosure check `licon.7` to tap contacts. Every reported marker fails the block.
- The generator cross-checks physical instances against the original `dut.sp`. LVS compares the extracted layout with a flattened reference, checks pin names, checks MOS widths and counts before parallel reduction, and compares nominal passive values within 1% using the [process models](src/anakim_layout/tech.py).
- Sweeps run negative controls for deliberate DRC and LVS faults on each process. The control violations in `summary.json` belong to temporary test cells. The layout index reports violations for the actual designs.

These checks cover individual blocks. Foundry signoff, full-chip fill and density, parasitic extraction and post-layout simulation remain outside the sweep.

See the [project license](LICENSE) and [third-party notices](licenses/NOTICE.txt) for the origins and licenses of the integrated code and rule decks.
