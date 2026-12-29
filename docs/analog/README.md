# OTA, op-amp, bandgap and LDO layouts

**All 357 released topology and process pairs passed GDS readback, design rule checks (DRC) and layout versus schematic comparison (LVS).** At the same design IDs, `--refine-wires` cut total channel wire by 10.10% from compact placement and 3.35% from `--short-wires`. It retained 272 of 292 functional schematic cases after extraction on SKY130 and GF180MCU.

[Layout measurements and hashes](layouts.csv) · [Corner measurements](corners.csv) · [Comparison script](../../benchmarks/compare_analog.py)

## Physical coverage

The four categories contain 159 distinct topologies. Each build uses one released sizing per available process. All three modes passed every block and the deliberate DRC and LVS faults were detected on each process.

| Family | SKY130 | GF180MCU | FreePDK45 | ASAP7 | Shorter than compact | Shorter than `--short-wires` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| OTA | 8 | 8 | 8 | 8 | 22/32 | 21/32 |
| Op-amp | 132 | 42 | 42 | 42 | 246/258 | 226/258 |
| Bandgap | 7 | 7 | 7 | 7 | 26/28 | 17/28 |
| LDO | 12 | 9 | 9 | 9 | 36/39 | 31/39 |
| **Total** | **159** | **66** | **66** | **66** | **330/357** | **295/357** |

Channel wire counts the horizontal routes between groups and the vertical connections to them. Total length fell from 247.377 mm in compact mode to 230.104 mm with `--short-wires` and 222.391 mm with `--refine-wires`. Compared with `--short-wires`, 295 layouts had shorter routes and 62 tied. None grew in area and 147 shrank. Relative to compact placement, 43 grew in area by up to 1.70%.

The four standard examples also passed **448 combinations of minimum and maximum physical sizes** across the four processes. The table gives total channel wire in µm at the selected release ID, compact → refined. The last column counts additional sizing checks per process.

| Example | SKY130 | GF180MCU | FreePDK45 | ASAP7 | Sizes |
| --- | ---: | ---: | ---: | ---: | ---: |
| `ota_5t` | 336.205 → 334.670 | 132.680 → 130.700 | 44.710 → 44.710 | 31.443 → 31.443 | 8 |
| `miller_2stage` | 197.765 → 196.165 | 286.610 → 283.970 | 175.085 → 174.125 | 39.996 → 35.244 | 64 |
| `dual_pnp` | 159.810 → 124.385 | 173.065 → 156.565 | 832.285 → 577.330 | 431.181 → 157.767 | 8 |
| `miller_pass` | 210.370 → 196.390 | 299.680 → 287.800 | 172.595 → 157.195 | 192.769 → 182.617 | 32 |

### How refinement works

The [placer](../../src/anakim_layout/placement.py) starts with the short-wire layout. It tries up to two rounds of 512 routes each. A trial can put matched transistors next to each other or nest pairs around a shared axis, swap two intact groups on a row, or reverse a capacitor's bottom plate connection. The search combines these changes with upper-row shifts of up to eight slots per round. A slot keeps the two rows' vertical wires on separate columns. Finally it tries assigning one port at a time to either edge and lets the router place the other ports.

The search accepts a shorter route or an equal length at smaller area. The area limit stays at the original short-wire outline, including wire ends that can project above the last track on a single row. Matched devices retain their reflected access, and split capacitor plates change together. Port locations and surrounding metal can change. The comparison checks the device cell definitions against compact placement and replays every refined plan. All 357 replays matched their GDS bytes. The [block scope](../scope.md) still applies.

Across the full library, all 139 representatives passed with refinement enabled. The default build passed all 7,710 blocks, matched the [release index](../release/index.csv) and replayed every GDS and plan byte for byte.

## Electrical results

Each case pairs a schematic replay with a simulation that includes the layout's wiring resistance and capacitance. All 225 SKY130 and GF180MCU layouts ran at the typical (TT), slow (SS) and fast (FF) process corners in each mode. The four standard examples passed all 24 cases in each mode. FreePDK45 and ASAP7 have physical verification only in this flow.

| Family | Simulated cases | Functional schematic | Retained compact | Retained short | Retained refined |
| --- | ---: | ---: | ---: | ---: | ---: |
| OTA | 48 | 44 | 44 | 44 | 44 |
| Op-amp | 522 | 177 | 161 | 163 | 166 |
| Bandgap | 42 | 38 | 36 | 37 | 37 |
| LDO | 63 | 33 | 23 | 25 | 25 |
| **Total** | **675** | **292** | **264** | **269** | **272** |

The refined layouts kept all 269 cases retained by the short-wire pass. **20 cases across 13 layouts still lost function.** In 19 of the 675 cases the schematic replay disagreed with the release. One of these, GF180MCU `git_tobi_ptat` at TT, is included in the 20 losses. Of the 290 functional schematic cases agreeing with the release, 271 retained function. Magic needed [lumped extraction on selected nets](../postlayout/families/README.md#coverage-and-interpretation) in 17 layouts in each mode. Excluding those layouts as well leaves 253 retained out of 271.

The [corner table](corners.csv) records the release and simulation classifications, the metric named in each row, OTA transconductance in S, transient output span in V and extraction limitations. The comparison checks each schematic measurement across all three modes and recomputes transconductance or output extrema from raw samples. Shorter routes can still reduce performance. At TT the GF180MCU `ota_5t` unity-gain frequency fell from 34.19 to 34.15 MHz while SKY130 rose from 65.44 to 65.60 MHz.

### Op-amp output variation

On GF180MCU `ag_sau_cfcc`, the placer moved PMOS devices 2 and 4 together, shifted the upper row right by 3.96 µm and connected the bottom plate of C26 to OUT in place of N9. Channel wire fell from 937.735 to 899.515 µm at 2,583.498 µm². These edits were measured together. The aligned GDS views show horizontal metal in blue, vertical metal in orange and connecting cuts in white.

**Short-wire layout**

![Short-wire routing through ten tracks on GF180MCU](short.svg)

**Refined layout**

![Refined routing over the same region after the row shift and plate change](refine.svg)

The op-amp test limits the output span over 500–600 ns to 2% of the supply. We repeated each changed outcome with a fourfold smaller maximum timestep. All spans below are in mV, short → refined.

| Process and circuit | Corner | Limit | 2 ns step | 0.5 ns step |
| --- | --- | ---: | ---: | ---: |
| GF180MCU `ag_sau_cfcc` | TT | 66 | 66.42 → 48.04 | 66.92 → 48.39 |
| GF180MCU `ag_sau_cfcc` | SS | 66 | 57.30 → 43.39 | 58.40 → 43.83 |
| GF180MCU `ag_sau_cfcc` | FF | 66 | 67.68 → 49.85 | 67.93 → 50.33 |
| SKY130 `lb_a82` | SS | 36 | 36.67 → 29.02 | 36.67 → 29.02 |

The FF trace still shows repeated dips. Passing this window leaves loop stability unverified. Blue is the short-wire result and orange is the refined result.

![FF output voltage over the scoring window and the difference between the two traces](response.svg)

Two additional changes involved nonfunctional schematic replays that disagreed with the release. GF180MCU `ag_yan_az` at SS changed from pass to fail after refinement. SKY130 `nested_miller` at TT changed from fail to pass. Both changes persisted at the smaller step. Neither counts as retained function.

## Reproduce

The archived 357 cases predate ICsprout55 and `current_sum`. With the updated dataset these commands cover 369 layouts and use the new default sizes. The [previous selections](../release/previous.csv) identify the 15 changed design IDs. To replay an individual old size, supply its `--topology`, `--pdk` and `--design-id`.

Use the [project setup](../../README.md#setup) and [simulation setup](../postlayout/README.md#run-the-checks). This run used KLayout 0.29.12, gdstk 0.9.62, Magic 8.3.720, open_pdks `196b1cb`, ngspice 36 and Anakim `ab58fac`. Start with a fresh directory.

```bash
mkdir -p build
run=$(mktemp -d build/analog.XXXXXX)
export OPENBLAS_NUM_THREADS=1
for mode in compact short refine; do
  options=()
  if [ "$mode" != compact ]; then options=("--${mode}-wires"); fi
  .venv/bin/anakim-layout --category ota opamp bandgap ldo "${options[@]}" \
    --out "$run/$mode" --jobs 6 --batch-size 12 || exit 1
done
for name in ota_5t miller_2stage dual_pnp miller_pass; do
  .venv/bin/python -m anakim_layout.verification.sweep --extremes --refine-wires \
    --topology "$name" --jobs 4 --out "$run/ext-$name" || exit 1
done
```

The simulation command returns a nonzero status on a schematic disagreement or a loss of function. Inspect each summary for missing comparisons and tool errors. The comparison requires all three complete runs.

```bash
tech=(--sky130 "$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech"
      --gf180mcu "$PDK_ROOT/gf180mcuC/libs.tech/magic/gf180mcuC.tech")
for mode in compact short refine; do
  .venv/bin/python -m anakim_layout.verification.postlayout --library "$run/$mode" \
    --families ota opamp bandgap ldo "${tech[@]}" --jobs 6 --out "$run/pex-$mode" \
    || cat "$run/pex-$mode/summary.json"
done
.venv/bin/python -m benchmarks.compare_analog --root "$run" --out "$run/report"
```

For the finer-step check, run the following for each mode. Substitute `sky130/opamp/lb_a82` and add `--corners SS` for the other recovery. Use a fresh output directory for each comparison.

```bash
for mode in short refine; do
  .venv/bin/python -m anakim_layout.verification.postlayout --refine "${tech[@]}" \
    --block "$run/$mode/gf180mcu/opamp/ag_sau_cfcc" --out "$run/fine-$mode"
done
```
