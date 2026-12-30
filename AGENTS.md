# Working on Anakim-Layout

## Setup

Run commands from the repository root. Use the existing `.venv` when available. For a new checkout, run `uv venv --python 3.10` and `uv pip install -e '.[test]'`. KLayout must be on PATH or set via `KLAYOUT`. Use `ANAKIM_ROOT` to point at the dataset if it is outside `../Anakim-main`. The generator reads the dataset without modifying it.

## Principle During Development

- Grill me when you are confused before coding.
- Wait for my decision for critical changes that diverge from the plan.
- Always check the simulation results from measurements/logs/simulated waveforms.
- Post-layout simulations with full RCs are the gold truth performance.
- Git commit&push to `main` at the end of each task.
- Maintain a `CHANGELOG.md` with brief description on what we have changed.
- Use concise and easy-to-follow language to write all documents. Structure each doc from a summary/conclusion to details. No jargon, explain key concepts.

## Where to make changes

The Python package is under `src/anakim_layout/`.

- `cli.py` checks the circuit inventory and schedules builds. `build.py` selects released sizes and records results.
- `circuit.py` reads the graphs and sizing tables. `config/representatives.json` picks one topology per class. `config/scope.json` documents individual passive exclusions.
- `tech.py` holds layer assignments, process dimensions and passive models. `devices/` draws cells, `placement.py` searches floorplans, `routing.py` assigns tracks and `layout.py` exports GDS. The gLayout-derived geometry lives here in the package.
- `reference.py` independently flattens the original `dut.sp` for comparison. Keep that source independent of placement and extraction.
- `verification/klayout.py` runs the bundled DRC decks and passes process data to `verification/decks/anakim.lvs`. Keep layer assignments and passive coefficients in `tech.py`. `verification/controls.py` checks that deliberate faults fail. Record changes to third-party material in `licenses/NOTICE.txt`.

## Checks

Use separate output directories under `build/` for experiments. Each CLI run replaces the index and summary at its output root. `layouts/` holds the verified dataset. Refresh it deliberately from a complete sweep.

```bash
.venv/bin/python -m pytest -q
.venv/bin/anakim-layout --pdk sky130 --topology ota_5t --out build/ota
.venv/bin/anakim-layout --out build/representatives
.venv/bin/anakim-layout --all --jobs 6 --out build/full
```

See [parameter coverage](docs/parameters.md) for the exhaustive sizing sweep. Use a fresh output directory for each run.

For shared geometry or verification changes, check both processes. The representative and full sweeps run the negative controls. A single-topology run skips them. Inspect `summary.json`, `index.csv` and the failing block's `result.json` and KLayout logs. Missing reports, DRC markers, LVS mismatches and wrong finger counts are failures.

Keep coordinates in integer nanometres on the process grid. Preserve per-finger widths and multiplicities, named ports and deterministic GDS output. Check changed cell geometry against the saved layouts. Explain intentional mask changes and keep verification aligned with the documented physical scope.
