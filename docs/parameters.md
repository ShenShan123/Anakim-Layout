# Parameter coverage

The [per-topology report](parameters.csv) covers SKY130 and GF180MCU, the two processes with physical device generators in this repository. Each row describes one topology on one process. The saved [layout library](../layouts/index.csv) still holds one released sizing for each row.

## Recorded run

**All 3,782,540 physical combinations passed generation, GDS readback, DRC and electrical comparison.** There were no unresolved failures across the 120 topology and process pairs.

The [verification summary](parameters.json) lists the tool versions, deck hashes, deliberate fault results and GDS digests. The run used the packaged LVS deck on 353,314 layouts, including all 315,824 distinct released inputs. In-process KLayout extraction covered every LDO and op-amp combination. The two methods overlapped on 109,718 layouts. Cached and uncached generation produced identical GDS bytes for all 353,314 cases compared.

Sixteen DRC batches covering 4,800 layouts timed out during the first run. All passed when rerun on the same files at lower concurrency. The totals include those cases once.

Each topology digest is SHA-256 over the concatenated binary GDS hashes in enumeration order. For LDO and op-amp sweeps, the run first hashed each group with fixed `ccpf` and `drive`, then hashed the concatenated group digests. This allowed independent generation, extraction and DRC runs to check that they tested the same files.

## Defining a case

The phase1 and phase5 tables contain 4,096 design IDs per topology and process. The sweep reads every ID, including simulations with failed functionality flags. It checks that TT, FF and SS are present and compares the graph's drawn devices with the flattened `dut.sp`. It then projects each design onto its physical parameters and checks that the individual devices, terminals and external ports are unchanged.

The 491,520 IDs reduce to 315,824 physical inputs. Supply and bias settings, ideal sources and [excluded components](scope.md) can vary without changing any masks. They do not add physical cases. The physical grid also includes combinations missing from the release tables.

| Family | Physical combinations across both processes |
| --- | ---: |
| LDO | 393,216 |
| Op-amp | 3,145,728 |
| Other 13 families | 243,596 |
| **Total** | **3,782,540** |

The axes come from `configs/spaces` in the dataset. The process-specific `ota_5t` pilot widths apply to MOS sizing. For OTAs, each width has multiplicity one and the maximum width also accepts the nine additional multipliers from `collection.json`. The three independent width and multiplicity pairs give 17³ cases per OTA and process. The other grids come from `transient.json` and `phase5-v3.json`. The enumerator keeps all variables used in drawn passive expressions.

## Checks

- Generation checks the physical instance list against the original schematic. The writer checks the process grid. The readback checks the GDS hierarchy and labeled ports.
- Block DRC uses the packaged decks and process settings. Layouts are placed at integer micrometre offsets with approximately 100 µm between blocks. A single violation or incomplete report fails the batch.
- The packaged LVS deck extracts one layout at a time against its own schematic, including a check of the MOS finger groups before simplification. Each comparison requires a new extracted netlist and LVS database.
- For the larger LDO and op-amp grids the optional in-process KLayout path extracts every case from GDS. It compares complete terminal networks with fixed external pin names, allowing internal net renaming and MOS source/drain exchange. It checks individual finger widths and lengths, joins series resistor folds and sums parallel capacitor units. Nominal resistance and capacitance must match within 1%. All released physical inputs also run through the packaged LVS deck.

The report counts unique cases in `generated`, `drc_clean` and `lvs_clean`. The `deck_lvs` and `python_extractions` columns overlap. Area extrema are routed bounding-box areas in µm². These checks do not establish analog performance, parasitics or foundry signoff.

## Repeating a sweep

Run from the repository root with the dataset available at `../Anakim-main` or via `ANAKIM_ROOT`. Install the optional Python KLayout bindings with `uv pip install -e '.[test,sweep]'` for the faster LDO and op-amp path. KLayout must also be on PATH or set via `KLAYOUT`.

```bash
# All physical combinations for a small topology
.venv/bin/python -m anakim_layout.verification.sweep --topology cmos_driver --pdk sky130 --out build/driver-grid

# Every distinct released physical input on both processes
.venv/bin/python -m anakim_layout.verification.sweep --released-only --jobs 6 --out build/release-grid

# Full grid, including combinations absent from the release
.venv/bin/python -m anakim_layout.verification.sweep --fast-lvs --jobs 6 --out build/all-grid
```

Omit `--fast-lvs` to run the packaged LVS deck for every case. Use `--readback-only` for a generation test without rule checking or extraction. The full sweep is compute intensive. The output directory must be empty. It receives `index.csv`, `summary.json` and `batches.jsonl`. Each batch records its starting index, count, checks and a digest of the ordered GDS hashes. A failed batch retains its inputs, GDS files and diagnostic logs. Check the requested verification mode in `summary.json` before interpreting the counts.
