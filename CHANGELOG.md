# Changelog

## 2026-12-28

- Added [routed plan replay and aligned GDS views](docs/agents/replay.md). Builds save a versioned `plan.json`, and `--replay` checks the reconstructed routing, ports and GDS hash before repeating block verification. The [mux pilot](docs/agents/pilot.md) now uses saved plans and the regular writer.
- Updated the [agent layout plan](docs/agents/README.md) to use aligned images, layer sections, 3D views, waveform plots and video during optimization. Added a [mux comparison](docs/agents/pilot.md#reading-the-visual-feedback) from saved GDS and ngspice traces.
