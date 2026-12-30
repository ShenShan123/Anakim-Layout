# Post-layout OTA verification with Magic and ngspice

See the [32 other circuit families](families/README.md) for DC and transient results on 245 additional layouts, including LDOs, comparators, op-amps and large arrays.

**44 of 48 cases met Anakim's transconductance criterion before and after layout.** The four exceptions were already below the threshold in the release. They were SKY130 `folded_cascode` and `git_alfio_raffc_deg`, each at TT and FF. The largest frequency change among designs with a unity crossing was an **85.0% drop** in the SKY130 `git_fan_smc_deg` at TT.

[All measurements](results.csv) · [Run summary](summary.json) · [Mirrored controls](mirrored.csv) · [Physical layout index](../expanded/index.csv)

![SKY130 TT differential gain curves. The five-transistor OTA has a small frequency shift. The Fan OTA drops from 3.05 MHz to 0.46 MHz at unity gain.](gain.svg)

The experiment used one released sizing for each of the eight OTA topologies on SKY130 and GF180MCU. Each of the 16 GDS files passed KLayout DRC and LVS. Magic extracted 352 MOS fingers, 16 intentional resistor strips, 19,555 interconnect resistors and 7,300 nonzero parasitic capacitors in total. Each schematic and extracted network ran at TT (25 °C), SS (125 °C) and FF (−40 °C). VDD was 1.8 V on SKY130 and 3.3 V on GF180MCU.

## Differences from the schematic

The table gives median absolute changes across all available pairs. Percentages use the simulated schematic value as the denominator. The final column checks the schematic replay against the released data.

| Metric | Pairs | Median absolute post-layout change | Largest absolute schematic replay error |
| --- | ---: | ---: | ---: |
| Clamped transconductance | 48 | 1.15% | 0.0026% |
| Supply power | 48 | 0.74% | 0.00016% |
| Gain at 1 Hz | 48 | 0.075 dB | 0.00088 dB |
| −3 dB bandwidth | 48 | 4.35% | 0.022% |
| Unity-gain frequency | 41 | 4.25% | 0.0036% |
| Supply rejection at 1 kHz | 48 | 0.145 dB | 0.00062 dB |
| Loaded pulse swing | 48 | 2.90 µV | 0.92 µV |

A blank frequency means that no falling crossing occurred in the sweep. SKY130 `git_alfio_raffc_deg` at SS gained a unity crossing at 297 kHz as its gain moved from −0.73 to +0.38 dB. Its 3 ns pulse swing changed from +0.112 to −0.046 µV. The small swing makes a percentage comparison misleading.

### Layout sensitivity

The two released [common-centroid layouts](../align/centroid.md#released-process-dimensions) also ran as mirrored controls. Both variants retained functionality at every corner. The TT results below compare **extracted** circuits at identical sizes.

| SKY130 block | Placement | Gain (dB) | Bandwidth (MHz) | Unity gain (MHz) |
| --- | --- | ---: | ---: | ---: |
| `ota_5t` | Mirrored | 29.23 | 2.095 | 64.46 |
| `ota_5t` | Common centroid | 29.27 | 2.119 | 65.44 |
| `source_degenerated` | Mirrored | 32.39 | 0.731 | 30.26 |
| `source_degenerated` | Common centroid | 32.39 | 0.723 | 29.92 |

The largest changes occurred in `git_fan_smc_deg`, which has single-finger inputs. To separate the effects, we reran its TT extracted deck with one change at a time. The first variant omits Magic's parasitic capacitors. The second multiplies the extracted wire resistances by 0.001. Both keep the original load, MOS junction geometry and physical resistor strips.

| TT model | SKY130 unity gain (MHz) | GF180MCU gm (mS) | GF180MCU gain (dB) |
| --- | ---: | ---: | ---: |
| Schematic | 3.052 | 0.655 | 62.49 |
| Extracted | 0.457 | 3.142 | 78.89 |
| Extracted with wire capacitances removed | 3.131 | 3.142 | 78.89 |
| Extracted with wire resistances scaled down | 0.440 | 0.656 | 62.50 |

These results point to capacitive loading on SKY130 and a resistance-sensitive operating point on GF180MCU. On GF180MCU the clamped output current at −1 mV changed from +2.77 to −2.28 µA. Inspect the high-impedance routes on SKY130 and voltage drops in the GF180MCU bias and supply paths before relying on this design. The gain changes and the small pulse reversal above persisted with 100× tighter solver tolerances and a 10 ps maximum transient step.

## Run the checks

For HSPICE and Spectre, see [Synopsys and Cadence setup and measurements](../commercial/README.md). The following commands use the default ngspice engine.

Use the [project setup](../../README.md#setup), a headless Tcl build of Magic with `extresist`, the compiled open_pdks technology files and ngspice. The recorded runs used [Magic 8.3.720 and open_pdks 196b1cb](../align/centroid.md#reproduce-the-benchmark) and ngspice 36. Set `PDK_ROOT` to the installed open_pdks tree. Keep the adjacent technology include files. The MOS model cards come from Anakim's `pdks/<process>/<revision>` tree or the absolute paths in its optional `configs/local/pdks.json`. The runner verifies the revision and card checksums.

From the repository root, generate a single block and run all three corners in a new output directory.

```bash
.venv/bin/anakim-layout --pdk sky130 --topology ota_5t --out build/ota-example
.venv/bin/python -m anakim_layout.verification.postlayout \
  --block build/ota-example/sky130/ota/ota_5t \
  --sky130 "$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech" \
  --out build/ota-sim
```

For all OTAs in a verified library, use the output of the [full sweep](../../README.md#generate-and-verify).

```bash
.venv/bin/python -m anakim_layout.verification.postlayout \
  --library build/full --jobs 6 \
  --sky130 "$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech" \
  --gf180mcu "$PDK_ROOT/gf180mcuC/libs.tech/magic/gf180mcuC.tech" \
  --out build/ota-sweep
```

Use `--magic` and `--ngspice` for alternate executable paths. Use `--corners TT` for a typical-corner check. To reproduce the mirrored controls, generate the two SKY130 blocks separately with `--mirror-only` and repeat the single-block command on each.

The output includes `summary.json` and `results.csv`. Under each `<pdk>/<topology>/` directory, `pex/` contains the Magic script, log, extraction files and raw `rc.spice`. Each corner contains `result.json` and separate `pre/` and `post/` directories with ngspice decks, logs and numerical traces. The post-layout decks include model translation and the external testbench. In the CSV, `release_` fields are original measurements, `pre_` fields are schematic replays, `post_` fields are extracted simulations and `delta_` fields are post minus pre in the stated units.

## Checks and limitations

- The runner verifies the GDS and source checksums, physical verification results, ports, sizing, corner and design ID. It reads an independent schematic from `dut.sp` and restores the excluded ideal cascode and bias sources on both sides.
- Magic reads a flattened GDS so that the wells and transistors share the same cell. Extraction requests every net, keeps coupling capacitance and disables resistance simplification. Magic emitted distributed resistance for 189 of 224 entries in its net counts. The counts include internal device nodes. Nets without a distributed network retain the lumped terms Magic supplies. This limits the precision of the resistance estimate.
- Only the connectivity check collapses wire resistances. It compares every device, width, length, body, gate and named port, allowing source/drain interchange and a 1% nominal resistor tolerance. The simulated circuit preserves the RC network and junction geometry. Intentional poly strips use [nominal process coefficients](../../src/anakim_layout/tech.py) without a separate resistor temperature model. All three corners use the same extracted RC values.
- The [ngspice driver](../../src/anakim_layout/verification/ota.py) implements the experiments in Anakim's `circuits/ota/shared/tb_{dc,ac,pulse}.sp`. DC clamps the output at half supply and measures gm across ±1 mV differential input at 0.65 VDD common mode. AC uses a 0.5 pF load, a 1e12 H DC clamp and 12 samples per decade from 1 Hz to 1 THz. It interpolates the first falling thresholds between samples. A separate 1 kHz rail excitation measures supply rejection. The pulse bench uses 1 kΩ to half supply and 0.5 pF to ground, switching from −1 to +1 mV over 0.5–0.6 ns. Swing is the difference between 3 ns and 0.4 ns.
- Extraction failures, incomplete or nonfinite sweeps and simulator errors stop the run. The command also returns nonzero if the schematic misses the release's gm tolerance (0.1% relative or 1 nS absolute), changes functionality classification, or a functional schematic falls below 1 µS after extraction. The `reproduced` field covers schematic gm and classification. Other metrics are reported for engineering review. The release sets no acceptance limits here for gain, speed or pulse swing.
- This OTA study covers the released OTA class. It does not establish statistical matching, noise, stability margins, yield or foundry signoff.
