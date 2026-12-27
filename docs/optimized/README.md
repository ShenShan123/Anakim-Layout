# Optimized class representatives

The [expanded build](current_index.csv) passed [DRC and LVS](current_summary.json) on 61 layouts in 37 classes. Across [183 paired simulations](combined.json), all 177 functional schematic cases retained function. Six were already nonfunctional. The original 57 examples and four later additions are reported separately so that the effect of optimization can be compared on the same circuits.

## Original 33 classes

The [57 layouts](index.csv) cover the same 33 SKY130 and 24 GF180MCU examples as the [original comparison](../coverage/README.md#electrical-results). Three use new [published sizes](../../src/anakim_layout/config/optimized.json). The other 54 GDS files match the archived representatives byte for byte. Default sizing and the saved `layouts/` library remain unchanged.

**All 165 functional schematic cases retained function after extraction.** This resolves the five previous losses under the published test criteria. The LC stage needs a separate timing qualification, described [below](#lc-stage-startup-and-control-response).

| Process | Layouts passing DRC and LVS | TT, SS and FF comparisons | Functional schematic | Functional after extraction | Lost |
| --- | ---: | ---: | ---: | ---: | ---: |
| SKY130 | 33 | 99 | 93 | 93 | 0 |
| GF180MCU | 24 | 72 | 72 | 72 | 0 |
| Total | 57 | 171 | 165 | 165 | 0 |

The [comparison table](results.csv) and [simulation summary](simulation.json) count each layout once at each corner. All schematic classifications agree with the released classifications. The previous LC-stage TT schematic replay disagreed with the release. Selecting a size that also reproduces TT raised the functional denominator from 164 to 165. The former losses were SKY130 latch TT and SS, GF180MCU mux SS, and SKY130 LC stage SS and FF.

The original SKY130 clock bank `sky_at_3484` and tuning circuit `sky_at_1154` remain nonfunctional at all corners in the release, schematic replay and extracted simulation. Two [other topologies](alternatives.csv) from those families passed DRC, LVS and all three paired tests. The largest extracted clock feedthrough for `git_hd_clockbank` was 2.34 mV. The smallest extracted ripple for `git_hd_ring` was 1.81 V. These six additional comparisons are outside the totals.

## Four additional SKY130 classes

The adjacent release added [four classes](../../src/anakim_layout/config/additional_representatives.json) during this study. The [additional measurements](interfaces.csv) cover the primary transient benches at both standard and fourfold finer maximum time steps. All 12 pairs passed at both resolutions. The combined summary joins these results to the 171 comparisons above after checking each GDS hash, source hash, design, model revision and condition against the 61-layout build.

| Class | Topology | Worst extracted value across TT, SS and FF | Minimum |
| --- | --- | ---: | ---: |
| Current port | `port_at_0102` | 0.792 A/A absolute current gain | 0.01 A/A |
| Mixer | `port_at_0497` | 655.0 µV | 100 µV per wanted tone |
| RF stage | `port_at_0446` | 116.9 µV | 100 µV per wanted tone |
| Voltage amplifier | `port_at_0235` | 898.3 µV | 100 µV per wanted tone |

The tone measurements use the smaller of the two wanted amplitudes. These tests exercise the released drive, load and coherent measurement windows. At TT the mixer's first converted tone fell from 1.733 to 1.007 mV, a 41.9% decrease. The RF stage has the smallest margin. Secondary AC and noise measurements remain open.

## Changes to the three layouts

| Layout | Original area (µm²) | Final area (µm²) | Change | Extracted metric and limit | TT at 25 °C | SS at 125 °C | FF at −40 °C |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| [SKY130 n_latch](comparator.csv) | 3,047.87 | 872.59 | −71.4% | Decision margin ≥ 360 mV | 516.81 | 455.49 | 562.36 |
| [GF180MCU tg_mux](mux.csv) | 1,617.98 | 1,080.61 | −33.2% | Maximum error ≤ 264 mV | 127.42 | 169.46 | 104.38 |
| [SKY130 sky_at_1197](lcstage.csv) | 3,650.23 | 3,616.12 | −0.9% | Control gain, magnitude ≥ 0.01 V/V | −0.03398 | −0.05658 | −0.01266 |

The three areas sum to 5,569.33 µm², down **33.0%** from 8,316.08 µm². Across all 57 layouts the sum fell 0.44% from 619,610.60 to 616,863.86 µm². These are individual GDS bounding boxes. The electrical tests use 1.8 V on SKY130 and 3.3 V on GF180MCU.

- **Latch.** Retained 1,100 nm and the 16 kΩ tail resistance. Each load changed from 1,280 to 160 kΩ and from 128 to 64 fF. The previous 64 fF alternative had more margin but occupied 2,899.32 µm². An 80 kΩ trial reached only 383.52 mV at SS. The selected design clears the limit by 95.49 mV at SS and keeps absolute reset error below 2.40 mV. TT supply power rose from 10.21 to 10.92 µW.
- **Mux.** Retained 1,300 nm. Changed the capacitance from 0.2 to 0.1 pF, load from 320 to 160 kΩ and series resistance from 6.4 to 3.2 kΩ. The previous 1,600 nm option occupied 1,631.15 µm² and reached 225.11 mV error at SS. The new mux keeps the selected branch above 2.58 V against a 1.65 V minimum. TT supply power rose from 14.53 to 14.63 µW.
- **LC stage.** Changed `width` and `mir` from 600 and 1,800 nm to 750 nm each. The released bias parameter `vb` changed from 0.252952 to 0.287195. Average final output was 39.18 mV at TT, 44.99 mV at SS and 46.34 mV at FF. All fall within the 18–1,782 mV range. Maximum late ripple was 8.64 mV against 90 mV allowed. TT supply power fell from 40.07 to 22.89 µW.

The [sizing trials](sizing.csv) contain 23 latch and mux designs simulated at all three corners before route refinement. The [earlier LC sizing trials](../coverage/sky_at_1197.csv) include the three IDs marked functional at all corners. Only the 750 nm pair reproduced all three schematic classifications. These trials establish trade-offs among the tested options. Other physical sizes can have different optima.

## What placement contributed

The [fixed-size comparison](fixed_size.csv) holds the new design IDs, schematic models, stimuli and scoring windows fixed. Each compact and optimized GDS passed its own DRC and LVS. Wire length counts channel trunks and risers.

| Layout | Compact → final wire (µm) | Compact → final area (µm²) | Effect at fixed sizing |
| --- | ---: | ---: | --- |
| Latch | 282.155 → 259.910 | 883.94 → 872.59 | SS margin rose from 448.32 to 455.49 mV. |
| Mux | 316.935 → 316.935 | 1,080.61 → 1,080.61 | GDS bytes match. Resizing accounts for the improvement. |
| LC stage | 2,284.470 → 2,044.125 | 3,565.11 → 3,616.12 | TT gain changed from −0.00668 to −0.03398. FF changed from +0.02765 to −0.01266. |

The optional search tries swaps within each row, moving tap banks and matched passive groups together. It also evaluates MIM plate connections in pairs or whole arrays, with at most 1,024 trials per generic refinement. It favors shorter channel wiring within a 2% area budget. On ties it prefers less area and then supply connections on bottom plates. Specialized array plans are unchanged.

For the 750 nm LC pair the [measured floorplan](../../src/anakim_layout/config/floorplans.json) keeps matched devices adjacent and moves the VOUT1 well bank into the row of passive devices. It also swaps the VDD and VSS bank order. The lower plates of C36 and C38 change from VOUT1 and N31 to VSS and N24 respectively. C37 keeps VOUT1 on its lower plate.

The narrower capacitor bay changes the MIM masks. Each capacitor keeps two units, with plate dimensions changing from 15,625 × 15,620 to 13,410 × 18,195 nm. The modeled total changes from 0.9999962 to 0.9999996 pF per capacitor against a 1 pF target. The MOS and resistor cell masks match the same-size compact control. The final layout retains all 39 MOS fingers and seven symmetry pairs and cuts one of the 18 tracks. It uses 10.5% less wire for 1.43% more area at this sizing.

## LC-stage startup and control response

The primary bench starts from zero energy and changes the control voltage from 0.45 to 1.35 V at 100 ns. It subtracts the mean output at 70–95 ns from the mean at 450–500 ns, then divides by 0.90 V. A startup transient alone can produce a passing score. At TT and FF, holding the input constant gave almost the same late output as stepping it. The absolute gain threshold therefore says little about control action at those two corners.

![Extracted LC output at three corners. The startup traces overlap at TT and FF. Both delayed pulses lower the output relative to the constant input.](response.png)

The [20 µs experiment](response.csv) uses a constant 0.45 V reference, the original step held high and a separate pair of 1.35 V pulses at 2–3.5 and 12–16 µs. The three waveforms share breakpoints and 1 ns transitions. All differences below subtract the held-input mean at the same time. The left plot shades the original late window. The right shades both high intervals.

| Corner | Early step, 450–500 ns (mV) | First pulse, 3.4–3.5 µs (mV) | Second pulse, 15–16 µs (mV) | Recovery, 19–20 µs (mV) |
| --- | ---: | ---: | ---: | ---: |
| TT | +0.002 | −15.89 | −15.68 | +0.011 |
| SS | −16.290 | −18.01 | −18.01 | +0.011 |
| FF | −0.006 | −12.57 | −14.45 | +0.019 |

These values use a 1 ns maximum step. Reducing it to 250 ps shifted the delayed pulse differences by less than 2 µV. The [placement comparison](placements.csv) shows why the tests include two pulses. At FF, another candidate passed the startup test but responded by only 0.97 mV to the second pulse. The chosen layout responded by at least 12.57 mV to each delayed pulse at every corner. The residual after the second pulse was below 0.02 mV in magnitude.

The schematic replay showed less than 1 µV of change with either delayed pulse relative to its own held-input reference. Its published-window gains were −0.02672, −0.07724 and −0.01193 V/V. The release reports −0.08128, −0.07269 and −0.08033 V/V. The functional labels agree, but the extracted pulse response and numerical gains differ from the schematic. Treat this result as verification of the tested stimuli and windows. Steady-state transfer, operation at arbitrary timing and silicon performance remain open.

## Verification scope

- The [physical summary](summary.json) records KLayout 0.29.12, deck hashes and both sets of negative controls. The [sizing grids](grids.csv) and [37 batch digests](batches.jsonl) cover all 4,096 latch sizes, 4,096 mux sizes and 64 LC width pairs with `--short-wires`. All 8,256 passed GDS readback and both decks. Of the 64 LC combinations, 12 have published design IDs. Only the measured sizes have electrical results. Exhaustive physical verification of the [archived 23,100,236-input grid](../parameters.md) and subsequent releases remains open.
- The [finer-step checks](refined.csv) cover all 15 comparisons for the three classes, including the GF180MCU latch and SKY130 mux. Both sides of each paired transient used a fourfold smaller maximum step. The largest absolute change in the three selected post-layout metrics was 38.5 µV for decision margin, 15.2 µV for mux error and 0.00000087 V/V for control gain.
- Magic 8.3.720 and ngspice 36 used the [existing extraction and bench flow](../postlayout/families/README.md#coverage-and-interpretation) with open_pdks 196b1cb. No representative needed the supply or connectivity fallback. Magic distributed 18 of the 43 nets in the LC stage. Other nets retain the available lumped terms. The LC comparison restores L39 and D46 as external components on both sides. The RC network is fixed across model corners. Intentional resistor and MIM values use nominal coefficients. SKY130 `sky_at_0772` has a floating gate and raised singular matrix warnings before convergence. The results do not establish mismatch, noise, extracted RC corner or foundry signoff performance.

## Reproduce

Follow the [simulation setup](../postlayout/README.md#run-the-checks) with the matching Anakim sources and model cards, Magic on PATH and the compiled technology files. Use fresh output paths for each run. The [fixed release](../release/README.md) adds five more SKY130 representatives and two optimized selections. The representative commands now include 66 layouts. Filter by the 57 design IDs in [index.csv](index.csv) to compare the original set, or by the 61 IDs in [current_index.csv](current_index.csv) for the extended study.

```bash
uv pip install -e '.[simulation]'
export OPENBLAS_NUM_THREADS=1
sky="$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech"
gf="$PDK_ROOT/gf180mcuC/libs.tech/magic/gf180mcuC.tech"

.venv/bin/anakim-layout --optimized --jobs 6 --out build/opt-reps
.venv/bin/python -m anakim_layout.verification.postlayout \
  --library build/opt-reps --representatives --jobs 6 \
  --sky130 "$sky" --gf180mcu "$gf" --out build/opt-sim
.venv/bin/python -m anakim_layout.verification.postlayout \
  --library build/opt-reps --families comparator lcstage mux --refine --jobs 6 \
  --sky130 "$sky" --gf180mcu "$gf" --out build/opt-refined
.venv/bin/python -m anakim_layout.verification.postlayout \
  --library build/opt-reps --families currentport mixer rfstage voltageamp --refine --jobs 6 \
  --sky130 "$sky" --out build/opt-interfaces
.venv/bin/python -m benchmarks.lc_response \
  --block build/opt-reps/sky130/lcstage/sky_at_1197 --sky130 "$sky" \
  --jobs 6 --out build/opt-response

.venv/bin/python -m anakim_layout.verification.sweep --short-wires \
  --pdk sky130 --topology n_latch --jobs 6 --out build/opt-latch-grid
.venv/bin/python -m anakim_layout.verification.sweep --short-wires \
  --pdk gf180mcu --topology tg_mux --jobs 6 --out build/opt-mux-grid
.venv/bin/python -m anakim_layout.verification.sweep --short-wires \
  --pdk sky130 --topology sky_at_1197 --jobs 5 --out build/opt-lc-grid
```

To reproduce a compact control, select the corresponding `--pdk`, `--topology` and `--design-id` from [fixed_size.csv](fixed_size.csv). Repeat with `--short-wires` in a separate directory for the optimized placement. The LC placement constraints apply only to SKY130 `sky_at_1197` at the specified physical widths. For the two additional examples, build `--pdk sky130 --topology git_hd_clockbank` or `--pdk sky130 --topology git_hd_ring` with default sizing. Simulate each with `--block` pointing at the directory containing its verified `result.json`.
