# Anakim-Layout

Generate hierarchical GDSII from the Anakim phase1 and phase5 releases and verify each block with KLayout. The package includes planar MOS devices, contact arrays and tap rings adapted from gLayout, ASAP7 FinFETs, on-chip passives, a placer, a channel router and the verification decks. It runs without a separate gLayout or ALIGN checkout.

[Release results](docs/release/README.md) · [Layout index](docs/release/index.csv) · [Verification summary](docs/release/summary.json) · [Sizing coverage](docs/parameters.md) · [Class representatives](src/anakim_layout/config/representatives.json) · [Contributor guide](AGENTS.md)

The fixed Anakim release covers **7,078 topologies in 42 categories**. All **7,760** supported topology and process pairs passed GDS readback, KLayout DRC and LVS at one released sizing each. The generator reads each phase's `cells.csv` to find the available processes and sizing counts. It checks the release graphs against `circuits/*/*/dut.sp`. The `smoke/` simulations and `shared/` testbenches are outside this inventory.

| Process | Classes | Released topologies | Examples in the default run |
| --- | ---: | ---: | ---: |
| SKY130 | 42 | 7,078 | 42 |
| GF180MCU | 24 | 203 | 24 |
| [FreePDK45](docs/freepdk45.md) | 31 | 212 | 31 |
| [ASAP7](docs/asap7.md) | 42 | 221 | 42 |
| [ICsprout55](docs/icsprout55/README.md) | 42 | 46 | 42 |

The [index](docs/release/index.csv) lists paths relative to the output directory of an `--all` run. Filter on `representative=True` to find the 181 default examples. [Process-specific choices](src/anakim_layout/config/process_representatives.json) cover classes where the usual example has no released sizes.

The [ICsprout55 sweep](docs/icsprout55/README.md) verified all 3,345 distinct physical inputs across 3,712 design IDs. All 46 selected blocks also passed the upstream Calibre DRC checks for individual blocks. The dataset update added a bandgap on the other four processes and changed [15 default selections](docs/release/previous.csv) among the existing 7,710 layouts.

The [extended ICsprout55 release](docs/icsprout55/extended/README.md) covers **70 topologies** at 55 nm. All 70 compact layouts passed KLayout and Calibre block checks. Select this technology with `--pdk icsprout55` and point `ANAKIM_ROOT` at the matching release.

## Preserve a block interface

The [layout worker](docs/agents/interfaces.md) can hold selected ports and device groups fixed, screen routing keepouts and report movement on all five processes. Open the [offline folded-cascode review](docs/agents/folded.html) locally to follow nets from schematic terminals to GDS contacts, interconnect loads and waveforms. The [saved ICsprout55 plan](docs/agents/folded-plan.json) shortened channel wire by 3.55 µm at unchanged area. Full RC checks confirmed function at three corners. The output pin moved and its load increased.

## Compact layouts with matched devices

Across the 1,794 topology and process pairs with a previous layout, the compact placer reduced total routed area by **24.0%** at fixed design IDs. [Area and symmetry results](docs/expanded/area.md) include both improvements and regressions. The [original library](layouts/index.csv) preserves 120 verified GDS files from the [earlier area study](docs/area.md).

The placer recognizes differential pairs, regenerative pairs, current mirrors, corresponding branch devices and matched passive loads from the sized netlist. It keeps each pair on one row, with mirrored physical cells and terminal access. Related pairs can share an axis. For large banks it also evaluates adjacent pairs to keep the connections short.

For the PA, receiver and transmitter, the placer follows symmetry through external windings before drawing the on-chip branches. The [RF results](docs/release/README.md) give the matched device counts, block boundaries and extracted responses.

**Common-centroid inputs** are the default for matched complementary differential inputs with an even count of at least four fingers per device. Each side contains half of each device in an ABBA arrangement. Separate source nets keep their own diffusion. Smaller and odd counts retain mirrored whole devices. Use `--mirror-only` for a compact comparison at the same sizing. The [matching study](docs/align/centroid.md) measures the area and input loading trade-offs.

The floorplan search tries one or two facing rows, different resistor folds, capacitor aspect ratios, MIM array dimensions and alignments. Equal-value passives use identical cells. For linearizer, shunt, flash and resistor DAC arrays, the placer keeps repeated stages near their ladder taps. It compares resistor folds at several row heights and can fit a separate row of high-value resistors to the opposite bank. Resistor DAC trees place each mux between its subtrees. Large arrays can produce long, narrow blocks.

PMOS groups with different body nets occupy separate n-wells. On SKY130 and GF180MCU, a non-substrate NMOS body gets its own p-well with a local tap, a deep n-well tied to VDD and an outer substrate tap tied to VSS. SKY130 defines the p-well by an opening in the n-well mask. GF180MCU uses LVPWELL. FreePDK45 uses explicit tapped p-wells and n-wells with the VTG implant. Its [block model](docs/freepdk45.md) treats separate well regions as separate body nets.

[ASAP7](docs/asap7.md) draws 20 nm gates crossing one to twelve fins per finger. Each bank has dedicated body taps. The block extractor treats enclosed openings in the well mask as separate substrate regions. This assumption preserves the body connections in 19 circuits with independently biased NMOS devices. Physical substrate isolation remains unverified.

The router places labeled ports on either horizontal end of the channel. Disjoint nets can share a track, and a standalone MOS bank can use its tap bar as the supply trunk. The search minimizes the routed bounding-box area among the candidates it evaluates, with shorter wiring breaking ties. The search is bounded and does not prove a global minimum.

Use `--refine-wires` to extend `--short-wires` at the same sizing. In the [OTA, op-amp, bandgap and LDO study](docs/analog/README.md), all 357 layouts passed block checks across four processes. Refinement reduced total channel wire by 3.35% from `--short-wires` and 10.10% from compact placement. On SKY130 and GF180MCU, 272 of 292 functional schematic cases retained function after extraction.

Each new block includes a [replayable plan](docs/agents/replay.md). Use `--replay` to reconstruct the selected groups and route without another floorplan search. Render aligned SVG views and query exact GDS masks with `python -m anakim_layout.views`. The [fixed-size mux experiment](docs/agents/pilot.md) compares five placements and routes with extracted simulations at three corners. Use the [agent worker](docs/agents/worker.md) to inspect and edit verified layouts, compare simulations and promote a replayed result. See the [benchmarks](docs/agents/evaluation.md) and [design plan](docs/agents/README.md).

The index and each `result.json` give the GDS bounding-box dimensions in `width_nm` and `height_nm`, the area in `area_um2`, the number of horizontal tracks in `routing_tracks` and the gap between rows in `channel_nm`. Check `ports_nm` for the new pin positions. The index includes the GDS SHA-256 and a count of `symmetry_pairs`. In `result.json`, each pair names its left and right instances, role and vertical reflection axis `axis_nm`. For a pair with `pattern` set to `ABBA`, the two physical references contain AB and BA respectively. The device named by `left` occupies the outer groups (A) and `right` the inner groups (B). Instance coordinates are GDS reference origins. Apply `mirrored` across the local x axis before `rotation_deg` and translation.

### Comparison with ALIGN

The [common-centroid benchmark](docs/align/centroid.md) compares actual GDS geometry and extracted input parasitics with mirrored placement and ALIGN. The [original SKY130 benchmark](docs/align/README.md) covers ten OTA test cases and a separate set of exact released sizes.

### Synopsys and Cadence

The [commercial tool guide](docs/commercial/README.md) covers GDS import and readback with **Virtuoso** and **Custom Compiler**, paired simulations with **HSPICE** and **Spectre**, and **StarRC** and **Quantus** extraction for ICsprout55 MOS-only blocks. Both editors preserved the five process versions of `ota_5t`. All 24 ICsprout55 OTA comparisons with extracted interconnect passed. See the [measurements](docs/commercial/measurements.csv) for the GF180MCU mux failure at SS.

### Post-layout simulation

The [optimized examples](docs/release/optimized.csv) include two new SKY130 selections. The PA and VCO retained function after extraction at TT, SS and FF. The default PA missed the slow-corner threshold and the default VCO lost oscillation at all three corners. See the [paired measurements and limitations](docs/release/README.md#rf-simulations).

Magic extraction supports SKY130 and GF180MCU. Use ngspice by default or select `--simulator hspice` or `--simulator spectre`. With either commercial simulator, `--extractor klayout` checks nominal devices on all five processes. The separate [ICsprout55 HSPICE comparison](docs/icsprout55/README.md#simulation) uses nominal KLayout devices and omits interconnect parasitics.

The [optimized representatives](docs/optimized/README.md) passed KLayout DRC and LVS on both Magic processes. Magic extraction and ngspice retained all 165 functional schematic cases in the original 171 comparisons. The [four additional SKY130 classes](src/anakim_layout/config/additional_representatives.json) brought the total to 177 retained in 183 comparisons. Six cases were already nonfunctional before extraction. The LC stage passed the published startup test. Separate 20 µs tests confirmed a response to two delayed control pulses at every corner and exposed a difference from the schematic.

The optional Magic and ngspice flow compares verified layouts with independent schematic replays at the released TT, SS and FF conditions. The [non-OTA study](docs/postlayout/families/README.md) covers 245 layouts in 32 classes. Of 511 functional schematic cases, 466 retained function and 45 lost it after extraction. See the [735 comparisons](docs/postlayout/families/results.csv) for corner-level outcomes and extraction limitations.

The [OTA study](docs/postlayout/README.md) adds 48 comparisons across eight topologies on both processes. All 44 previously functional cases retained their transconductance classification. The largest unity-gain frequency loss was 85% on the SKY130 `git_fan_smc_deg` at TT.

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

# One FreePDK45 example per available class, with negative controls
.venv/bin/anakim-layout --pdk freepdk45 --out build/freepdk45

# All 46 ICsprout55 topologies at one released size each
.venv/bin/anakim-layout --pdk icsprout55 --all --out build/ics55

# All 212 FreePDK45 topologies at one released size each
.venv/bin/anakim-layout --pdk freepdk45 --all --batch-size 64 --out build/freepdk45-all

# One ASAP7 FinFET layout, or all 221 released ASAP7 topologies
.venv/bin/anakim-layout --pdk asap7 --topology ota_5t --out build/asap7-ota
.venv/bin/anakim-layout --pdk asap7 --all --batch-size 64 --out build/asap7-all

# Largest flash array on all four processes with released sizes for this array
.venv/bin/anakim-layout --topology sys_flash_edge_128 --out build/flash

# Hierarchical systems only
.venv/bin/anakim-layout --modules --jobs 6 --out build/modules

# All released topologies in the selected categories
.venv/bin/anakim-layout --category lna mixer pa receiver transmitter vco --out build/radio

# Refine all four analog families at the default released sizes on each available process
.venv/bin/anakim-layout --category ota opamp bandgap ldo --refine-wires --batch-size 16 --out build/analog-refined

# A SKY130-only import, with the process inferred from the release
.venv/bin/anakim-layout --topology sky_at_0772 --out build/currentstage

# One representative per class and available process
.venv/bin/anakim-layout --out build/examples

# Same representatives with five characterized design and routing selections
.venv/bin/anakim-layout --optimized --out build/optimized

# All released topology and process pairs with shared DRC arrays
.venv/bin/anakim-layout --all --batch-size 64 --jobs 6 --out build/full

# All combinations of minimum and maximum physical sizes, including mixed extremes
.venv/bin/python -m anakim_layout.verification.sweep --extremes --jobs 6 --out build/extremes

# Reproduce a particular release design
.venv/bin/anakim-layout --topology ota_5t --pdk sky130 \
  --design-id 001650c11ca34e0641f80adeb3f7655719bbb1733f6ef54d3f50d64fcf0263d1 --out build/one

# Unit tests and audit of the saved sweep when present
.venv/bin/python -m pytest -q
```

The same CLI is available as `python -m anakim_layout`. Use a separate output directory for each run. The CLI replaces `index.csv` and `summary.json` in that directory and returns a nonzero status on failure.

Default selection prefers the most functional schematic corners, then sizes suitable for MIM capacitors, then smaller converter arrays. The MIM preference applies only to SKY130 and GF180MCU. The design ID breaks ties. The `functional_corners` field describes the source simulations. Physical verification alone cannot establish electrical performance.

Use `--optimized` to select [five specific released IDs](src/anakim_layout/config/optimized.json) and refine their placement. Other layouts keep their usual selection. Use `--short-wires` independently to refine a chosen sizing, including an explicit `--design-id`. It tries whole-bank swaps and MIM plate connections within 2% of the compact area estimate. Two [characterized floorplans](src/anakim_layout/config/floorplans.json) apply to specific SKY130 sizes. Specialized array floorplans keep their existing router. Each block report includes `routing_length_nm` and the bottom-plate nets in `mim_bottom`. See the [simulation commands](docs/release/README.md#reproduce) to verify new builds.

`--refine-wires` includes the short-wire pass, then tries alternative orders inside transistor banks, whole-group moves, capacitor connections, upper-row offsets and port sides. The extra search caps area at the short-wire result. It leaves specialized arrays and characterized floorplans intact. Check `ports_nm` before integration because a port can move to the opposite edge.

### Hierarchical systems and template previews

The fixed inventory has no pending templates. The preview switches below apply to checkouts with registered imports awaiting publication. Unreleased sources stay outside the released sweeps.

Flat DUTs in `configs/spaces/git_circuits.json` or `configs/spaces/blocks.json` can be built before their simulation tables are published. Use `--templates` to preview them together, or name one with `--topology`. The preview takes the lower middle entry on each physical sizing axis. It runs the same block checks and leaves the design ID and functional corner count blank. The [building-block previews](docs/coverage/templates.csv) cover 1,540 cores and 589 driven variants on SKY130. Other flat imports use the processes available for their class.

Published designs move automatically to `--all` and the default parameter sweeps. Add `--templates` to the [parameter sweep](docs/parameters.md#repeating-a-sweep) to check unpublished grids separately.

The 56 released hierarchical systems in `configs/spaces/modules.json` and `module_candidates.json` cover eight classes, including current DACs, gain banks, power gates and sensor hubs. The placer groups each numbered selector with its corresponding signal path. In the largest flash encoder, 1,532 MOS devices and 128 resistors connect to 385 named ports, including the interface to ideal behavioral elements. With more than 96 ports the router samples split points at the quartiles and the nearest-edge assignment to bound runtime.

All 34 previously pending flat templates now have released designs. The [earlier preview results](docs/expanded/templates/index.csv) describe the pre-publication sizes.

### Outputs

Each `<pdk>/<class>/<topology>/` directory contains the GDS, reference and extracted netlists, LVS database and `result.json`. The record includes the release ID, source and GDS hashes, sizes, ports, placements, drawn passive values, omitted devices and verification results. Coordinates use nanometres except for `bounds_um`.

By default each block has its own DRC report and logs. With `--batch-size 64`, up to 64 layouts from one process share a DRC array and KLayout startups. Each LVS comparison still runs against its own schematic. For a shared run, follow `drc.batch` from the output root to the array GDS, DRC report, logs and `members.json` with per-block offsets and hashes. Any DRC marker fails the whole group. Use `--batch-size 1` to isolate violations.

The run's `summary.json` records the KLayout version, DRC options and SHA-256 hashes of the decks and LVS process data. All blocks share the [Anakim LVS deck](src/anakim_layout/verification/decks/anakim.lvs). The [Python runner](src/anakim_layout/verification/klayout.py) passes the layer map and passive coefficients for the selected process to KLayout at runtime.

## What the checks cover

The physical circuit includes every MOS device and the on-chip resistors and capacitors. Nets shared with external or ideal components become labeled pins. See the [circuit boundaries](docs/scope.md) and [per-instance exclusions](src/anakim_layout/config/scope.json).

- KLayout uses the [packaged DRC decks](src/anakim_layout/verification/decks). GF180MCU uses 5LM, 9K top metal and MIM option B. SKY130 enables FEOL, BEOL and grid checks, uses the metal 3 capacitor stack, and applies the tap enclosure check `licon.7` to tap contacts. The [FreePDK45](docs/freepdk45.md), [ASAP7](docs/asap7.md) and [ICsprout55](docs/icsprout55/README.md) decks check the generated layers through metal 3 and the passive recognition markers. Every reported marker fails the block.
- The generator independently derives the physical instances, omitted elements and block pins from `dut.sp`, including the sense nodes of ideal controlled sources. LVS compares the extracted layout with the flattened reference, checks pin names, checks per-finger width or fin count and multiplicity before parallel reduction, and compares nominal passive values within 1% using the [process models](src/anakim_layout/tech.py).
- The runner checks the KLayout database and extracted netlist for each comparison. Close resistor values can make the ladder pairing ambiguous. The runner retries those mismatches at 0.5% resistance tolerance and requires a clean result. The [release summary](docs/release/summary.json) identifies each retry.
- GDS readback measures the gate crossings in each distinct MOS cell, checks the recorded contributions of split passives, and verifies the transforms and reflected access vias of matched pairs. The common-centroid benchmark also traces labeled inputs to the gate channels and checks their area-weighted centers.
- Sweeps run negative controls for deliberate DRC and LVS faults on each process. The control violations in `summary.json` belong to temporary test cells. The layout index reports violations for the actual designs.

These checks cover individual blocks. Run [Magic input extraction](docs/align/centroid.md#extract-a-verified-block) or [paired schematic and extracted simulations](docs/postlayout/families/README.md#reproduce) separately from the physical sweep. Foundry signoff and full-chip fill and density remain outside the scope of these checks.

See the [project license](LICENSE) and [third-party notices](licenses/NOTICE.txt) for the origins and licenses of the integrated code and rule decks.
