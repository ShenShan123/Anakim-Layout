# Layouts for the fixed Anakim release

The [layout index](index.csv) and [KLayout report](summary.json) cover **7,760 verified blocks**. Each row identifies one released design. The five process libraries cover 1,095,404 design IDs in the source tables. The [sizing report](../parameters.md) distinguishes those IDs from the combinations that went through physical verification.

| Process | Circuit categories | Topologies | Representatives | Released design IDs |
| --- | ---: | ---: | ---: | ---: |
| SKY130 | 42 | 7,078 | 42 | 334,772 |
| GF180MCU | 24 | 203 | 24 | 252,092 |
| FreePDK45 | 31 | 212 | 31 | 252,380 |
| ASAP7 | 42 | 221 | 42 | 252,448 |
| [ICsprout55](../icsprout55/README.md) | 42 | 46 | 42 | 3,712 |

All 7,078 topologies have SKY130 sizes. The other 682 rows use the same topologies on other processes. The generator keeps the design ID, size per finger, multiplicity and terminal network for each selected process. It reads the dataset in place. See the source checkout's `docs/source-audit.md` for attribution and the usage terms for the eight `ampic_*` adaptations.

## Verification

KLayout 0.29.12 ran 252 DRC checks, with up to 64 blocks from one process per run. The generator reads back each GDS before it assembles a DRC array. Blocks have 100 µm clearance and use integer micrometre translations. The array builder compares the binary definitions of cells before sharing them. Each member retains its own reference, extracted netlist, LVS database and result. The batch report records the array hash and the member offsets. An incomplete report or any DRC marker fails the batch.

All five processes passed the negative controls. Two sensor hubs on each of the original four processes required the stricter 0.5% resistor tolerance. All 181 separately built representatives matched their full-build GDS hashes. The full [replay check](../../benchmarks/check_replay.py) reproduced all 7,760 GDS files and plan records byte for byte.

The update added 46 ICsprout55 layouts and the `current_sum` bandgap on the original four processes. Of the previous 7,710 rows, 7,695 were unchanged. Additional released sizes changed the selection for 15 OTA and LDO cases across `git_alfio_raffc_deg`, `git_fan_smc_deg`, `ag_basic` and `git_lead_ldo`. The [previous selections](previous.csv) keep the earlier studies linked to their measured devices and hashes. The original library in `layouts/` remains available.

The [ICsprout55 checks](../icsprout55/README.md) cover all 3,345 released physical inputs and all 470 endpoint combinations. The following two endpoint reports predate the addition of `current_sum`. Its 16 endpoint combinations passed on each of the four processes with released sizes.

The [ASAP7 endpoint sweep](asap7-extremes.csv) passed readback, DRC and LVS on all 4,298 combinations of fin counts, finger multiplicities and other physical parameters. The [summary](asap7-extremes.json) includes a missing-fin control. The [ASAP7 guide](../asap7.md) explains the drawn channel height used by the comparator, the well model and passive estimates.

The [FreePDK45 endpoint sweep](freepdk45-extremes.csv) passed readback, DRC and LVS on all 4,258 combinations. The [summary](freepdk45-extremes.json) records the deck hashes and controls. See the [FreePDK45 guide](../freepdk45.md) for the VTG geometry, well assumptions and nominal passive models.

The [nine-category sizing check](sizes.csv) covered the 128 current-port, voltage-amplifier, RF-stage, LNA, mixer, PA, VCO, receiver and transmitter topologies. The [summary](sizes.json) records 1,716 released SKY130 designs and 1,464 distinct physical inputs. All passed GDS readback, DRC and LVS. This includes 216 physical inputs across the nine AICircuit adaptations. The [PA and VCO grids](rf-grid.csv) also passed with the routing refinement enabled for all 128 combinations of pilot widths. See the [grid summary](rf-grid.json).

### Mask changes

- The two PMOS banks in `gap_gym_fe_09` and `gap_gym_fe_25` have separate body nets. Reusing a supply tap left 955 nm between their n-wells. The router now leaves at least the process well spacing between facing PMOS banks. For both SKY130 examples the gap grew by 315 nm to 1,270 nm. The tap and its supply trunk move together. The device cells are unchanged. All 64 width combinations per design passed DRC and LVS.
- The RF placer traces corresponding branches through external components and checks that exchanging them preserves the schematic terminals and winding orientation. It keeps local differential and mirror constraints. The remaining equal devices receive reflected placement and access. For the transmitter, the netlist lists the two ends of Cv2 in the opposite order from Cv3. The placer connects corresponding nodes to the same physical plate.
- These changes affected five GDS files compared with the initial build after adding the new circuit boundaries. The table shows the three RF cases. The two others are the well-spacing corrections above.

| Block | MOS devices | Fingers | Drawn R / C | Pins | Reflected pairs before → after | Area before → after (µm²) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| PA | 8 | 64 | 0 / 4 | 18 | 0 → 6 | 5,682.33 → 5,660.31 |
| Receiver | 16 | 88 | 14 / 14 | 22 | 14 → 22 | 41,991.53 → 42,383.53 |
| Transmitter | 18 | 144 | 4 / 10 | 25 | 6 → 15 | 24,176.89 → 24,150.55 |

See [physical scope](../scope.md) for the exact boundary. The circuits retain their on-chip MOS networks and passives. The off-chip windings, mutual coupling and specified fixture resistors return in both simulation decks.

## RF simulations

The [optimized index](optimized.csv) and [physical report](optimized.json) cover the 66 SKY130 and GF180MCU representatives. The 61 layouts from the [previous study](../optimized/current_index.csv) have the same design IDs and GDS hashes. The two new selections apply only with `--optimized`. Each uses a published design and the routing refinement. Explicit sizing with `--design-id` remains available.

The [corner results](radio.csv) record 24 paired schematic and extracted simulations from Magic 8.3.720 and ngspice 36. Each row names the actual GDS, design, condition, supply treatment and sizing. The scoring uses Anakim's transient functionality criteria. TT, SS and FF refer to the released model and temperature conditions. The same parasitic network is used at all three corners.

| SKY130 example | Functional before extraction | Functional after extraction | Observation |
| --- | ---: | ---: | --- |
| LNA, default | 3/3 | 3/3 | Both output tones cleared 0.1 mV at every corner. |
| PA, default | 3/3 | 2/3 | At SS the weaker tone fell to 0.405 mV. |
| PA, alternate sizing with original wire refinement | 3/3 | 2/3 | At SS the weaker tone reached 0.446 mV. |
| PA, optimized | 3/3 | 3/3 | At SS the two tones reached 0.510 and 0.568 mV against a 0.500 mV threshold. |
| VCO, default | 3/3 | 0/3 | Oscillation decayed after extraction. Missing frequencies stay blank. |
| VCO, optimized | 3/3 | 3/3 | The tank sustained oscillation at both controls, from 1.016 to 1.029 GHz across corners. |
| Receiver, default | 0/3 | 0/3 | Both wanted tones were already too small in the source simulation. |
| Transmitter, default, lumped supplies | 0/3 | 0/3 | The load response was already below threshold in the source simulation. |

The PA trial and optimized rows use the same 2,300 and 3,000 nm widths. The optimized version keeps matched transistors adjacent and shifts the upper bank one slot left. The VSS trunk is 840 nm wide and the four drain-capacitor trunks are 1,120 nm wide. Relative to the compact placement at this sizing, routed length fell from 978.85 to 978.56 µm and area grew 1.95% from 5,660.31 to 5,770.44 µm². Its slow-corner margin is only 9.6 µV. The trial rows preserve the intermediate result before adding these [placement constraints](../../src/anakim_layout/config/floorplans.json).

The VCO selection uses 3,000 and 900 nm widths and `vb=0.541348`. The routing refinement reduced wire length from 493.075 to 479.150 µm at this sizing. Both the PA and VCO retained identical device-cell definitions compared with their compact controls at the selected sizes. The two oscillator benches measure the time between the first and eleventh rising zero crossings after 80 ns. The receiver and PA simulations restore the external circuit, including ordered inductor references on the PA coupling cards.

The fully distributed transmitter simulations exceeded the original 600 s limit at all three corners. Only the explicit `--lumped-supplies` replay completed. It omits distributed supply resistance on VDD and VSS. Those three rows cannot establish the response with distributed supply resistance. The runner now allows up to one hour for each transmitter simulation. Physical DRC and LVS use the complete routed supply geometry for every block.

These checks do not cover transformer layout, EM coupling, phase noise, extracted RC corners or foundry signoff. The source functionality flags describe the schematic. They are independent of the physical pass flags.

## Reproduce

Use the [repository setup](../../README.md#setup) and separate output directories. The optional simulations also need [Magic technology files and model cards](../postlayout/README.md#run-the-checks).

```bash
.venv/bin/anakim-layout --all --jobs 16 --batch-size 64 --out build/release
.venv/bin/anakim-layout --jobs 6 --out build/default-examples
.venv/bin/anakim-layout --optimized --jobs 8 --out build/optimized-examples
.venv/bin/python -m anakim_layout.verification.sweep --pdk asap7 --extremes --jobs 18 --out build/asap7-endpoints
.venv/bin/python -m anakim_layout.verification.sweep --pdk freepdk45 --extremes --jobs 14 \
  --out build/freepdk45-endpoints
.venv/bin/python -m anakim_layout.verification.sweep --pdk sky130 --released-only --jobs 7 \
  --category currentport voltageamp rfstage lna mixer pa vco receiver transmitter \
  --out build/new-sizes
.venv/bin/python -m anakim_layout.verification.sweep --pdk sky130 --category pa vco \
  --short-wires --jobs 5 --out build/rf-grid

export OPENBLAS_NUM_THREADS=1
sky="$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech"
.venv/bin/python -m anakim_layout.verification.postlayout \
  --library build/default-examples --families lna pa vco receiver \
  --sky130 "$sky" --jobs 4 --out build/default-radio
.venv/bin/python -m anakim_layout.verification.postlayout \
  --library build/default-examples --families transmitter --lumped-supplies \
  --sky130 "$sky" --jobs 3 --out build/transmitter-lumped
.venv/bin/python -m anakim_layout.verification.postlayout \
  --library build/optimized-examples --families pa vco \
  --sky130 "$sky" --jobs 3 --out build/optimized-radio
```

The default radio simulation command returns a nonzero status for the PA and VCO losses. Inspect its per-corner results. The optimized PA and VCO replay retained all six functional cases.
