# Post-layout simulation across 32 circuit families

Magic extracted 245 verified GDS layouts. ngspice completed all 735 schematic and extracted comparisons at the released TT, SS and FF conditions. The [results](results.csv) link every row to its design ID, corner, condition ID, transistor model revision and GDS checksum. See the [summary](summary.json) and the separate [OTA study](../README.md).

**466 of 511 functional schematic cases retained function.** The remaining 45 lost function across 27 layouts. Three previously nonfunctional cases became functional after extraction. A case is one layout at one corner. The 221 cases that failed on both sides need a working baseline before assessing layout sensitivity.

| Process | Layouts | Cases | Functional before | Retained | Lost | Gained | Functional after |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| SKY130 | 127 | 381 | 223 | 201 | 22 | 2 | 203 |
| GF180MCU | 118 | 354 | 288 | 265 | 23 | 1 | 266 |
| Total | 245 | 735 | 511 | 466 | 45 | 3 | 469 |

The schematic replay agreed with the release classification in 717 cases. The other 18 involved 12 op-amp, four LDO, one bandgap and one LC stage comparisons. The only loss among those 18 was GF180MCU `git_tobi_ptat` at TT. Treat that result as inconclusive. The release labels the original design nonfunctional at that corner.

## Where to investigate

| Family and measurements | Functional before | Lost | Functional after |
| --- | ---: | ---: | ---: |
| [Op-amp](opamp.csv) | 101 | 11 | 91 |
| [LDO](ldo.csv) | 30 | 10 | 20 |
| [Sampler](sampler.csv) | 20 | 7 | 13 |
| [Comparator](comparator.csv) | 20 | 6 | 14 |
| [Sensor hub](sensorhub.csv) | 18 | 3 | 15 |
| [Bandgap](bandgap.csv) | 38 | 2 | 36 |
| [Multiplexer](mux.csv) | 15 | 2 | 13 |
| [LC stage](lcstage.csv) | 2 | 2 | 1 |
| [Converter](converter.csv) | 19 | 1 | 18 |
| [Delay](delay.csv) | 24 | 1 | 23 |

All **42 transient losses** persisted when both simulations were repeated with a fourfold smaller maximum time step. The [repeat results](refined.csv) use the original condition IDs. The remaining three losses came from the sensor hub DC sweep.

- **Supply routing on SKY130.** The 104-channel `bank_sensorhub_direct_104` lost its input response at every corner. At TT its unloaded output changed by only 0.40 mV across a 0.90 V input sweep. Schematic gain was 0.729 and extracted gain was 0.00044. In a separate [diagnostic run](sensorhub_lumped.csv), omitting only VDD and VSS wire resistance restored gain to 0.702. Check rail drops along the resistor banks and decoder, then compare wider supply conductors and additional feed points. The main results retain the extracted supplies.
- **LDO output variation.** GF180MCU `pmos_feedback` and `pmos_input` lost function in all three corners. At TT the `pmos_feedback` output span over 1.8–2.0 µs rose from 10.1 mV to 442.2 mV. The test allows 3% of VDD, or 99 mV. Check loop stability under the extracted load before changing compensation.
- **Comparator margin.** At SKY130 TT the `n_latch` decision margin fell from 479 mV to 334 mV against a 360 mV minimum. The SS case failed too. Review parasitic loading on the regenerative and input branches together with their matching.
- **Passing cases can still move.** The [883-transistor flash preamplifier](flash.csv) retained function on both processes at all corners. GF180MCU TT gain fell from 0.999 to 0.946. Check the measured deltas against design targets even when the functional flag stays unchanged.

![Sensor hub voltages with and without extracted supply resistance](sensorhub.svg)

[Sensor hub data](sensorhub_tt.csv) include the five unloaded points above and a separate midscale measurement with an additional 100 kΩ load.

## Coverage and interpretation

The study uses one released sizing per selected topology and process. It includes all layouts for ADC, bandgap, charge pump, comparator, converter, DAC, delay, differential, filter, LDO, mux, op-amp, sampler and sensor. It includes class representatives for the other 18 non-OTA families, both 3-bit and 6-bit flash preamps and the [16 new bank layouts](../../expanded/banks.csv). The [layout index](../../expanded/index.csv) covers the broader physical sweep.

The [runner](../../../src/anakim_layout/verification/postlayout.py) checks the GDS and source hashes, DRC and LVS results, port names, finger counts, model card hashes, physical sizing and released conditions. The schematic comes from an independent traversal of `dut.sp`. Both benches restore the original external and ideal components, including behavioral sources. Each internal voltage probe uses the verified schematic-to-extracted net map. A distributed net is sampled at the mapped node.

- **DC transfer.** Flash, linearizer, shunt, resistor DAC, current DAC, gain bank, power gate and sensor hub use the original DC stimuli and power probes. For arrays with at least 256 fingers, the simulator opens capacitors and eliminates passive junctions by star-mesh reduction, retaining every MOS terminal and external pin. The raw extraction remains available. Large four-port GF180MCU flash arrays use independent DC points with schematic voltages as initial Newton guesses. The `.nodeset` hints are released before the final solution.
- **Transient response.** The other 24 families use their primary transient stimulus, loads and measurement windows. The adapter interpolates window boundaries and integrates over the actual time grid. Bandgaps use second-order Gear integration. A time-step failure triggers one paired retry with a fourfold smaller maximum step. GF180MCU `rail_switch_2to1` at FF needed that retry.
- **Scoring.** The [adapter](../../../src/anakim_layout/verification/families.py) calls the Anakim checkout's scoring functions. In each family CSV, `release_` denotes the published value where available, `pre_` and `post_` are ngspice measurements and `delta_` is post minus pre. `reproduced` means agreement on functional classification only. `lost_function` compares the two ngspice classifications. A blank release metric means no corresponding value was published.
- **Extraction limits.** Magic retains coupling capacitance and distributes resistance where available. For 21 layouts the distributed solver changed connectivity on isolated GF180MCU body nets or SKY130 local-interconnect resistor terminals. The runner repeated extraction with resistance omitted on the affected nets, kept the lumped capacitance and required the complete device network to match. See `lumped_nets` and `pex_lumped/retry.json`. Five losses use this approximation. Other nets without distributed extraction also retain only Magic's lumped terms. Any intentionally tied diffusion feedback must match device location, dimensions, polarity, pin and multiplicity.
- **Model limits.** Passive strips and MIM units use nominal process coefficients. Smaller metal plate capacitors must be present in the extracted coupling. The RC network is fixed across process corners. SKY130 `sky_at_0772` has a floating gate in the source, and ngspice issued singular matrix warnings before convergence. Treat its results with caution. These primary benches leave secondary AC, noise, statistical mismatch, full-chip power distribution and signoff checks open.

## Reproduce

Use the [Magic, open_pdks and ngspice setup](../README.md#run-the-checks) and the matching Anakim checkout, including its `src/anakim` package and released PDK cards. Set `ANAKIM_ROOT` if the checkout is outside `../Anakim-main`. From the repository root, install the optional scoring dependency and use a fresh output directory per run.

```bash
uv pip install -e '.[simulation]'
.venv/bin/anakim-layout --all --jobs 6 --out build/full
.venv/bin/python -m anakim_layout.verification.postlayout \
  --library build/full --family-study --jobs 6 \
  --sky130 "$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech" \
  --gf180mcu "$PDK_ROOT/gf180mcuC/libs.tech/magic/gf180mcuC.tech" \
  --out build/families
```

The study intentionally returns a nonzero status when a replay disagrees, function is lost or a run fails. Inspect `summary.json` for missing comparisons and tool errors separately. The output includes one CSV per family, a combined index and per-corner logs, traces, probes and decks. Large flash DC runs save the individual bias points under `post/point*/`.

Replace `--family-study` with `--families ldo comparator` for all layouts in those classes, or `--representatives` for one example of each available class and process including OTAs. With no library filters the default remains OTA-only. Use `--block build/full/sky130/comparator/n_latch --sky130 ...` in place of the library selection for one block. Add `--corners TT` for one corner. The optional `--lumped-supplies` reproduces the supply diagnostic on the sensor hub.

To repeat the transient losses from the main study, use the same model paths and library.

```bash
.venv/bin/python -m benchmarks.recheck_transients \
  --library build/full --results build/families/results.csv --jobs 6 \
  --sky130 "$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech" \
  --gf180mcu "$PDK_ROOT/gf180mcuC/libs.tech/magic/gf180mcuC.tech" \
  --out build/finer-steps
```
