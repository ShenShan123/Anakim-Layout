# Changelog

## 2026-12-30

- Isolated layout runs under `build/` and protected previous reports. LVS now rejects malformed pin and finger records and reports missing batch outputs per cell. CI checks the saved layouts, measurements, process data, independent reference and change records.

- Replaced the long README with a [bandgap walkthrough](README.md). The [guided agent example](docs/agents/bandgap.md) saves 2.400 µm of channel wire at fixed area and pin locations. It includes the verified plan, three-corner RC measurements and an offline review.

- Added [local and stage routing](docs/agents/local-routing.md) for fixed exits and blocked tracks. Checked alternating input rows and redundant supply vias separately on SKY130 and GF180MCU. Replayed all 7,760 archived layouts and verified 7,835 layouts with the expanded ICsprout55 inventory.

- Added [pin and device locks, routing keepouts, movement reports and offline layout review](docs/agents/interfaces.md). The viewer links circuit terminals, GDS channel paths, extracted loads and voltage traces. Screened 427 layout pairs across five processes.
- Extended [ICsprout55 support](docs/icsprout55/extended/README.md) to 70 topologies and 41,630 released physical sizes. Added StarRC and Quantus checks to the worker. A confirmed folded-cascode edit saved 3.55 µm of wire while preserving three pins and the PMOS group.

- Reviewed [Virtuoso Floorplan and CoLayout](docs/agents/layout-tools.md) for Anakim. Measured port movement across 357 layout pairs and checked three GF180MCU op-amp layouts with all six port sides fixed.

## 2026-12-29

- Recorded the development guidelines in [AGENTS.md](AGENTS.md) and reformatted tables in the [layout agent plan](docs/agents/README.md).

- Added [Synopsys and Cadence support](docs/commercial/README.md) for GDS readback, paired simulation and ICsprout55 interconnect extraction. Both editors preserved all five OTA layouts. StarRC and Quantus passed 24 OTA comparisons. HSPICE, Spectre and ngspice confirmed the GF180MCU mux loses function at SS after Magic extraction.

- Added [ICsprout55 v2](docs/icsprout55/README.md) across 42 categories. All 46 blocks, 3,345 distinct released sizes and 470 endpoint combinations passed KLayout checks. Calibre confirmed the block DRC results. All 24 nominal HSPICE comparisons passed. The five-process release now contains 7,760 layouts.

- Added `--refine-wires` to layout builds, plan replay and sizing sweeps. It shortened routing on 295 of 357 [OTA, op-amp, bandgap and LDO layouts](docs/analog/README.md) with no area increase over `--short-wires`. All 357 passed physical checks. Paired simulations retained 272 of 292 functional schematic cases on SKY130 and GF180MCU.

## 2026-12-28

- Implemented [verified layout sessions](docs/agents/worker.md) with bounded edits, resumable jobs, linked GDS and waveform views, paired electrical checks and fresh confirmation before promotion.
- Added whole-stage array moves, passive and bank choices, fixed port sides and [search benchmarks](docs/agents/evaluation.md). All 7,710 release layouts replayed byte-for-byte and 49,922 parameter extremes passed physical checks. The 600 paired search runs had 254 confirmed promotions and zero false acceptances.
- Added [routed plan replay and aligned GDS views](docs/agents/replay.md). Builds save a versioned `plan.json`, and `--replay` checks the reconstructed routing, ports and GDS hash before repeating block verification. The [mux pilot](docs/agents/pilot.md) now uses saved plans and the regular writer.
- Updated the [agent layout plan](docs/agents/README.md) to use aligned images, layer sections, 3D views, waveform plots and video during optimization. Added a [mux comparison](docs/agents/pilot.md#reading-the-visual-feedback) from saved GDS and ngspice traces.
