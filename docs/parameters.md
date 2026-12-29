# Parameter coverage

## Fixed release

The [current sweep](release/index.csv) covers one design for each of 7,760 supported topology and process pairs. Across five processes there are 1,095,404 released design IDs. The physical grids contain 70,800,010 combinations, including unreleased combinations. The full grid has 50,456 combinations of axis endpoints.

The [ICsprout55 sweep](icsprout55/README.md) checked all 3,345 distinct physical inputs from 3,712 released design IDs and all 470 endpoint combinations. The added `current_sum` bandgap passed all 64 endpoint combinations across the four other processes. The following reports cover the previous inventory.

The [ASAP7 sizing sweep](release/asap7-extremes.csv) passed readback, DRC and LVS on all 4,298 endpoint combinations across 220 topologies. The width axis is a count of fins per finger, with the OTA multiplicity linked to that count. Readback measures the individual FIN crossings. See the [summary](release/asap7-extremes.json) and [FinFET geometry](asap7.md).

The [FreePDK45 sizing sweep](release/freepdk45-extremes.csv) checked all 4,258 endpoint combinations across 211 topologies, including mixed extremes. All passed GDS readback, DRC and LVS. See the [summary](release/freepdk45-extremes.json) and [model assumptions](freepdk45.md).

The [additional sizing sweep](release/sizes.csv) checked all 1,716 released design IDs in the nine categories added since the 33-category archive. These project onto 1,464 distinct physical inputs across 128 SKY130 topologies. All passed GDS readback, DRC and LVS. The [optimized PA and VCO sweep](release/rf-grid.csv) additionally checked all 128 width combinations with `--short-wires`.

The LNA and receiver use `10k/vb` for drawn resistors. Their bias fraction is sampled continuously during collection. Each finite layout grid uses the 32 distinct released values of `vb` for that topology and process, checked against `icsprout55.json` for ICsprout55 or `transient.json` for the other processes. With eight widths on each of two MOS axes, each grid has 2,048 combinations. The `--released-only` mode keeps the actual triples. Biases used only by ideal sources and load settings used only by testbenches do not add geometry axes.

## Expanded release

The counts in this section describe the archived release. The [optimization study](optimized/README.md) adds complete KLayout DRC and LVS for the new placement option on three process and topology pairs, covering 8,256 physical inputs.

The [expanded index](expanded/index.csv) and [summary](expanded/summary.json) cover one sizing per published topology and process pair. The parameter enumerator also supports the larger grids. It reads each cell's train, validation and test counts from `cells.csv`, since a single class such as `opamp` can include several collection budgets.

The [common-centroid update](align/centroid.md) passed generation and GDS readback on 20,808 eligible OTA combinations. The six OTA topologies on both processes use six input finger counts (4, 6, 8, 10, 12 and 14), 17 mirror choices and 17 tail choices. An additional 288 batched DRC and LVS checks passed at all four combinations of the smallest and largest mirror and tail choices for each input count. The earlier exhaustive results below refer to their original geometry.

| Cohort | Topology and process pairs | IDs per pair | Physical grid size across pairs |
| --- | ---: | ---: | ---: |
| Original circuits | 120 | 4,096 | 3,782,540 |
| Linearizer, shunt, flash and resistor DAC arrays | 48 | 144 | 24,576 |
| Imported op-amps, LDOs and charge pump | 74 | 32 | 17,957,888 |
| SKY130 response circuits | 1,493 | 12 | 95,552 |
| Newly published flat imports | 59 | 12 | 1,182,336 |
| Hierarchical systems | 96 | 12 | 49,152 |
| Additional hierarchical banks | 16 | 24 | 8,192 |
| **Total** | **1,906** | | **23,100,236** |

The [expanded sizing sweep](coverage/sizing.csv) checked all 520,960 released IDs on SKY130 and GF180MCU. All 345,257 distinct physical inputs passed generation and GDS readback. KLayout checked one released design per pair and all 14,448 combinations of the smallest and largest values on each physical axis. This includes mixed sizes such as a wide NMOS, narrow PMOS and large ladder resistance. The 23,100,236 possible grid inputs include combinations absent from the release. Exhaustive DRC and LVS of the expanded grid remain open.

The [building-block sweep](coverage/templates.csv) separately covers 2,129 unpublished SKY130 templates. Each has eight NMOS and eight PMOS width choices. All 64 combinations per template passed readback. The 1,100 nm preview and the four combinations of minimum and maximum widths passed the decks for every template. See the [coverage report](coverage/README.md) for verification details and the post-layout results.

Arrays use the process pilot widths and the `rk_kohm` values from `scale.json`. Imported circuits use pilot widths and any compensation capacitance axis present in the schematic. All new families use the packaged LVS deck, including when `--fast-lvs` is requested. Batch size decreases for large instance counts to bound DRC memory use.

## Original exhaustive run

The [per-topology report](parameters.csv) and [layout library](../layouts/index.csv) cover the original 60 topologies on both processes. The counts and verification settings below refer to the archived layouts. The new matched placement has a separate [block sweep](expanded/summary.json).

**All 3,782,540 physical combinations passed generation, GDS readback, DRC and electrical comparison.** There were no unresolved failures across the 120 topology and process pairs.

The [verification summary](parameters.json) lists the tool versions, deck hashes, deliberate fault results and GDS digests. The run used the packaged LVS deck on 353,314 layouts, including all 315,824 distinct released inputs. In-process KLayout extraction covered every LDO and op-amp combination. The two methods overlapped on 109,718 layouts. Cached and uncached generation produced identical GDS bytes for all 353,314 cases compared.

Sixteen DRC batches covering 4,800 layouts timed out during the first run. All passed when rerun on the same files at lower concurrency. The totals include those cases once.

Each topology digest is SHA-256 over the concatenated binary GDS hashes in enumeration order. For LDO and op-amp sweeps, the run first hashed each group with fixed `ccpf` and `drive`, then hashed the concatenated group digests. This allowed independent generation, extraction and DRC runs to check that they tested the same files.

## Defining a case

The original phase1 and phase5 tables contain 4,096 design IDs per topology and process. The sweep reads every ID, including simulations with failed functionality flags. It checks that TT, FF and SS are present and compares the graph's drawn devices with the flattened `dut.sp`. It then projects each design onto its physical parameters and checks that the individual devices, terminals and external ports are unchanged.

The 491,520 IDs reduce to 315,824 physical inputs. Supply and bias settings, ideal sources and [excluded components](scope.md) can vary without changing any masks. They do not add physical cases. The physical grid also includes combinations missing from the release tables.

| Family | Physical combinations across both processes |
| --- | ---: |
| LDO | 393,216 |
| Op-amp | 3,145,728 |
| Other 13 families | 243,596 |
| **Total** | **3,782,540** |

The axes come from `configs/spaces` in the dataset. The process-specific `ota_5t` pilot widths apply to MOS sizing. For OTAs, each width has multiplicity one and the maximum width also accepts the nine additional multipliers from `collection.json`. The three independent width and multiplicity pairs give 17³ cases per OTA and process. The other grids come from `transient.json` and `phase5-v3.json`. The enumerator keeps all variables used in drawn passive expressions.

## Checks

- The release reader requires a single TT, FF and SS observation per design ID with identical topology, process and sizes. It rejects fractional multiplicities, fin counts and planar channel widths in nanometres. The reference reader derives the block interface from the original hierarchy, including explicit sense terminals and voltage references inside behavioral expressions.
- Generation checks the physical instance list against the original schematic. The writer checks the process grid. Readback checks GDS references, labeled ports and the sum of the recorded contributions of each passive. It intersects diffusion and poly in each distinct MOS cell to measure gate count, length and width, including nested strips in common-centroid pairs.
- Block DRC uses the packaged decks and process settings. Layouts are placed at integer micrometre offsets with approximately 100 µm between blocks. A single violation or incomplete report fails the batch.
- The packaged LVS deck extracts one layout at a time against its own schematic, including a check of the MOS finger groups before simplification. Each comparison requires a new extracted netlist and LVS database.
- For the larger LDO and op-amp grids the optional in-process KLayout path extracts every case from GDS. It compares complete terminal networks with fixed external pin names, allowing internal net renaming and MOS source/drain exchange. It checks individual finger widths and lengths, joins series resistor folds and sums parallel capacitor units. Nominal resistance and capacitance must match within 1%. All released physical inputs also run through the packaged LVS deck.

The report counts unique cases in `generated`, `drc_clean` and `lvs_clean`. The `deck_lvs` and `python_extractions` columns overlap. Area extrema are routed bounding-box areas in µm². These checks do not establish analog performance, parasitics or foundry signoff.

## Repeating a sweep

Run from the repository root with the dataset available at `../Anakim-main` or via `ANAKIM_ROOT`. Install the optional Python KLayout bindings with `uv pip install -e '.[test,sweep]'` for the faster LDO and op-amp path. KLayout must also be on PATH or set via `KLAYOUT`.

```bash
# All physical combinations for a small topology
.venv/bin/python -m anakim_layout.verification.sweep --topology cmos_driver --pdk sky130 --out build/driver-grid

# Released physical inputs for one or more categories
.venv/bin/python -m anakim_layout.verification.sweep --category receiver lna --released-only --out build/receiver-grid

# Check the released sizes of a large array without running the decks
.venv/bin/python -m anakim_layout.verification.sweep --topology flash_preamp_6b --released-only --readback-only --out build/flash-grid

# All mixed combinations of the two endpoints of each physical axis
.venv/bin/python -m anakim_layout.verification.sweep --extremes --jobs 6 --out build/extremes

# Rebuild and read back every distinct released input
.venv/bin/python -m anakim_layout.verification.sweep --released-only --readback-only --jobs 6 --out build/released

# Every distinct released physical input on all supported processes
.venv/bin/python -m anakim_layout.verification.sweep --released-only --jobs 6 --out build/release-grid

# Full grid, including combinations absent from the release
.venv/bin/python -m anakim_layout.verification.sweep --fast-lvs --jobs 6 --out build/all-grid
```

Use either `--extremes` or `--released-only`, or omit both for the full grid. The endpoint sweep keeps each width and multiplicity pair together. For example, the three independent sizing axes of SKY130 `ota_5t` each contribute (600 nm, 1 finger) and (3,000 nm, 14 fingers), giving eight combinations. The `planned` column records how many cases the selected mode requires for each topology and process.

Omit `--fast-lvs` to run the packaged LVS deck for every case. Use `--readback-only` for a generation test without rule checking or extraction. The full sweep is compute intensive. The output directory must be empty. It receives `index.csv`, `summary.json` and `batches.jsonl`. Each batch records its starting index, count, checks and a digest of the ordered GDS hashes. A failed batch retains its inputs, GDS files and diagnostic logs. Check the requested verification mode in `summary.json` before interpreting the counts.
