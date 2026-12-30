# Anakim-Layout

Generate a GDSII layout from a sized Anakim circuit, verify it with KLayout and optimize it with a layout agent. The generator places matched devices, folds passives, routes labeled pins and saves a replayable plan.

This tutorial builds the SKY130 `emitter_ballast` bandgap. The [agent tutorial](docs/agents/bandgap.md) then shortens its wiring by **2.400 µm** while keeping all six pins and the block outline fixed.

![GDS of the bandgap and two equal-scale views of its three PMOS devices before and after optimization](docs/agents/bandgap.svg)

## Setup

Run from the repository root with Python 3.10 or newer, [uv](https://docs.astral.sh/uv/) and KLayout on your path. Reuse an existing `.venv` if available.

```bash
uv venv --python 3.10
uv pip install -e '.[test]'
klayout -v
```

Place the Anakim dataset at `../Anakim-main` or set `ANAKIM_ROOT` to the checkout containing `circuits/` and `data/releases/{phase1,phase5}/`. The generator reads it in place. Set `KLAYOUT` if the batch executable is elsewhere.

## Generate and verify

Pin the design ID to reproduce the transistor sizes. Use a fresh output directory for each run.

```bash
mkdir -p build
run=$(mktemp -d build/bandgap.XXXXXX)
.venv/bin/anakim-layout --pdk sky130 --topology emitter_ballast --short-wires \
  --design-id 004cf04adea6ce5ff3f0fec49d8a618446eb59c12dbe7a85ffc1340fccc3f400 \
  --out "$run/base"
block="$run/base/sky130/bandgap/emitter_ballast"
.venv/bin/python -m anakim_layout.views "$block/emitter_ballast.gds" \
  --pdk sky130 --out "$run/view"
```

Look for **1/1 passed** and open `$run/view/view.svg`. The block is 33.04 × 46.90 µm with 152.615 µm of channel wire. The two external PNP devices and the ideal summer connect through boundary pins. The [simulation fixture](docs/agents/bandgap.md) restores them.

| Inspect | What to check |
| --- | --- |
| `$run/base/summary.json` and `index.csv` | The run is clean and the design ID matches. |
| `$block/result.json` | Design rule checks (DRC) have zero markers. Layout versus schematic (LVS) matches the independent reference. Check pin positions in `ports_nm`. |
| `$block/emitter_ballast.gds` and `plan.json` | Open the masks in KLayout or reproduce the exact layout with the command below. |

```bash
.venv/bin/anakim-layout --replay "$block/plan.json" --out "$run/replay"
cmp "$block/emitter_ballast.gds" "$run/replay/sky130/bandgap/emitter_ballast/emitter_ballast.gds"
```

Use [full-RC post-layout simulations](docs/postlayout/README.md) to judge electrical performance. DRC and LVS cover [individual blocks](docs/scope.md). Full-chip density, fill and foundry signoff are outside these checks.

## Where to go next

- [Optimize this bandgap with an agent](docs/agents/bandgap.md) and follow a net from its terminals to the extracted waveform.
- [Choose a generation mode](docs/generation.md), [compare matched inputs](docs/align/centroid.md) or [route around a keepout](docs/agents/local-routing.md).
- Explore the [fixed release](docs/release/README.md) of 7,760 verified layouts across SKY130, GF180MCU, [FreePDK45](docs/freepdk45.md), [ASAP7](docs/asap7.md) and [ICsprout55](docs/icsprout55/extended/README.md). See the [layout index](docs/release/index.csv), [sizing coverage](docs/parameters.md) and [commercial tool guide](docs/commercial/README.md).

[Contributor guide](AGENTS.md) · [License](LICENSE) · [Third-party notices](licenses/NOTICE.txt)
