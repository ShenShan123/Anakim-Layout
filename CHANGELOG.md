# Changelog

## 2026-12-31

- Extended `--refine-wires` to reorder transistors within a shared tap bank and replay those orders with matched-pair and body checks. [Rebuilt all 313 original electrical failures](docs/analog/banks/README.md) at fixed sizes. The measured ASAP7 `ag_yan_az` floorplan passed all 21 op-amp limits at three corners.

## 2026-12-30

- Restored layout generation when a checkout has pending standalone bandgap references. Kept those sources separate from released designs.
- Included metal extensions beyond passive rows in placement area comparisons.
- Added [analog sizing and post-layout verification](docs/analog/qualification/README.md) across five processes. The report separates physical checks, functional status and all 73 performance limits.
- Restored the [new-user tutorial](README.md) in the repository and package. It covers setup, layout generation, replay and a three-corner bandgap simulation.
- Reduced project guidance after [nine blinded trials](benchmarks/ablation/scores.csv). All three medians were 19/20. Kept measurements, replay files and third-party notices.
- Gave each default build a fresh directory under `build/`. Explicit output directories must be new or empty.
- Rejected malformed LVS reports and isolated missing batch outputs per cell. Added CI checks for saved layouts, measurements, process data, the independent schematic and change records.
- Added locked interfaces, local routing, offline review and the [bandgap example](examples/bandgap.py). Extended ICsprout55 coverage to 70 topologies.

## 2026-12-29

- Added ICsprout55, commercial tool support and wire refinement. Verified [7,760 layouts](docs/release/index.csv) across five processes.

## 2026-12-28

- Added routed plan replay, layout sessions, array edits and [search benchmarks](docs/agents/search.csv).
