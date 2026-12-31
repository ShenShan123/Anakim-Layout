# Post-layout verification of 395 analog blocks

**The [fixed-size follow-up](../banks/README.md) adds one qualifying layout, bringing the total to 83 of 395.** The original archive and counts below remain available for comparison.

All 395 original layouts passed DRC and LVS. Of these, 82 met every applicable electrical constraint at all three corners. Of the other 313, 187 failed basic functionality in at least one corner and 126 functioned at all corners but missed a limit or required measurement. There are no unfinished simulations in the selected set.

| Process | Layouts | Functional at all corners | Full pass | Baseline area (µm²) | Selected area (µm²) | Saved |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| SKY130 | 162 | 46 | 18 | 322,221.88 | 294,903.56 | 8.48% |
| GF180MCU | 69 | 47 | 18 | 244,996.40 | 231,871.62 | 5.36% |
| FreePDK45 | 69 | 46 | 19 | 525,713.02 | 451,530.11 | 14.11% |
| ASAP7 | 69 | 43 | 11 | 158,431.77 | 139,173.48 | 12.16% |
| ICsprout55 | 26 | 26 | 16 | 195,043.57 | 160,289.96 | 17.82% |
| **Total** | **395** | **208** | **82** | **1,446,406.64** | **1,277,768.73** | **11.66%** |

Full passes by circuit family were **22/38 OTAs, 23/263 op-amps, 23/39 bandgaps and 14/55 LDOs**. Magic and StarRC extraction account for 39 full passes. The other 43 use the channel estimate described below. Of the 395 selected layouts, 245 shrank, 44 kept the same area and 106 grew. The area total includes diagnostic layouts and changes in transistor and passive sizes.

Each row in the [index](index.csv) is one released topology and process. The [block archive](blocks.zip) contains the selected GDS, plan, independent schematic, extracted device netlist, physical report and electrical report for every row, including failed cases. Use the index's `gds` and `report` paths inside the archive.

The `ampic_` op-amps use Vishal Saxena's AMPICBench under CC BY-NC 4.0. ICsprout55 is a research preview. The [source notices](../../../licenses/NOTICE.txt) and the archive's `licenses/` directory provide attribution and terms.

## Reading the results

* `drc_clean` and `lvs_clean` are independent KLayout block checks. The [summary](summary.json) records the negative controls, including shorts, opens, pin swaps, size changes and deleted fingers.
* `full_pass` requires the original functional test and every applicable [numerical limit](limits.csv) across TT at 25 °C, SS at 125 °C and FF at −40 °C with the process's nominal supply. A missing measurement or failed analysis prevents a pass.
* The [corner table](corners.csv) records measurements in physical units. The `outside`, `missing` and `errors` columns list violations, absent required measurements and failed analyses respectively. A blank metric cell can also mean the metric does not apply to that family or corner. Voltage limits in units of VDD use each row's actual supply. The OTA transconductance span and bandgap voltage span use all three readings and appear once at TT. The bandgap temperature coefficient uses a separate temperature sweep.
* Area is the bounding box of the emitted GDS in µm². The baseline uses the generator's default released size and compact placement on each process. External devices, ideal sources, test loads, pads, fill and chip-level spacing are outside this area. The simulation wrapper restores the original external and ideal devices at the physical pins.

## Extraction scope

| Index value | Circuit model |
| --- | --- |
| `magic` | SKY130 and GF180MCU devices with junction geometry, distributed resistance and capacitance from Magic. The `lumped_nets` column identifies exceptions where the distributed solver changed connectivity. Those nets retain flat extraction. |
| `starrc` | MOS-only ICsprout55 blocks with Calibre CCI, StarRC typical interconnect, well diodes and extracted device geometry. |
| `channel_rc` | FreePDK45, ASAP7 and ICsprout55 blocks with passives where full-block extraction is unavailable. KLayout reads fingers, strips and plates. A second extraction removes top-level wiring and probes each landing. Distributed resistance and grounded capacitance reconnect the routed M2 trunks, M3 risers and vias. Collapsing these wire resistors must recover the source network. Local device wiring remains ideal and the estimate omits coupling between wires. |

These are research block checks. The three process corners describe transistor models. Interconnect uses nominal coefficients. The channel estimates have less coverage than full extraction. Foundry signoff, process variation in the passives, mismatch, Monte Carlo and supply sweeps beyond the specified benches remain outside this study. See the [technology inputs](../../../licenses/NOTICE.txt).

## Size and placement search

The [screen](../../../benchmarks/size_analog.py) checked 492,871 released sizes. Only 79 of the 395 pairs had any size meeting all limits and the original functionality tests before layout. For 146 pairs no released size was functional at even one corner. The inventory includes 165 released topologies. The eight pending bandgap sources have no released sizes and are excluded.

Of the 79 pairs with a fully passing schematic size, 77 had a qualifying layout. SKY130 `lowpass_reference` exceeded the startup limit and ASAP7 `ag_yan_az` had no valid settling time. Five other pairs achieved full passes despite having no qualifying release size. Those were `ota_5t` on SKY130, GF180MCU and ICsprout55, `source_degenerated` on ICsprout55, and `ampic_opamp1` on SKY130.

Within each pair the search first preserves full passes, then maximizes functional corners and minimizes absent or out-of-range measurements. It shortlists up to 12 designs by passive size and total MOS width, then routes the designs tied in the best performance group. A second search considers the ten full passes with the most headroom to their nearest limit and compares area among those retaining at least 80% of that headroom. This search compares compact and wire-refined plans. Physical verification and electrical simulation determine which candidates remain eligible.

The [selection step](../../../benchmarks/report_analog.py) takes the smallest measured full pass for each pair. If none passes, the archive preserves a diagnostic layout, prioritizing successful analyses, functional corners and fewer unmet measurements before area. The search is bounded and cannot prove a global area minimum or the impossibility of a passing size.

For each of the 171 pairs without a functional three-corner release size, the follow-up search tried 32 legal settings on the original schematic. Of 5,472 trials, 17 passed the three-corner functional screen. One additional GF180MCU `git_tobi_ptat` trial timed out and was excluded. The selected layout for that pair completed all three corners. Further trials adjusted bias, transistor widths, compensation capacitance, routing and capacitor orientation. Ten selected layouts have new sizes. Their design IDs are blank and their sizing vectors are in the plans and both block reports.

The initial Magic candidates also underwent 693 paired ngspice schematic and extracted comparisons. The schematic replay matched 686 release results under the repository's reproduction check. The extracted circuits lost basic function at 31 points and gained it at one. None of the 31 losses involved a size that cleared the entire pre-layout specification. The final selection uses the complete bench suite, including separate simulations for subsequent candidates.

For instance, SKY130 `ampic_opamp1` missed the 45° phase-margin limit with 0.68 pF of compensation. The 1 pF trial measured 48.25°, 47.97° and 50.12° at TT, SS and FF. Both 1 pF and 1.5 pF met all 21 limits at all three corners. Selecting 1 pF saved 251.02 µm² compared with 1.5 pF.

## Reproduction

Use the [root setup](../../../README.md) and the corresponding Anakim checkout with its simulation sources, configuration, Phase 1 and Phase 5 releases, and pinned device models. HSPICE runs the shared testbenches. In addition to KLayout, the complete sweep needs Magic with compiled SKY130A and GF180MCUC technologies, Calibre, StarRC and the local ICsprout55 physical kit. The examples use `ANAKIM_MAGIC_TECH` for the directory containing both compiled technologies and `ICS55_ROOT` for the physical kit.

```bash
uv pip install -e '.[test,simulation,sweep]'
export OPENBLAS_NUM_THREADS=1
run=$(mktemp -d build/analog.XXXXXX)
.venv/bin/anakim-layout --category ota opamp bandgap ldo --out "$run/base"
.venv/bin/python benchmarks/size_analog.py --out "$run/sizes" --reserve
.venv/bin/python benchmarks/qualify_analog.py --library "$run/sizes" \
  --out "$run/primary" --magic-tech "$ANAKIM_MAGIC_TECH" --icsprout55 "$ICS55_ROOT"
.venv/bin/python benchmarks/qualify_analog.py --library "$run/sizes/reserve" \
  --out "$run/second" --magic-tech "$ANAKIM_MAGIC_TECH" --icsprout55 "$ICS55_ROOT"
.venv/bin/python benchmarks/report_analog.py --baseline "$run/base" \
  --run "$run/sizes" "$run/primary" --run "$run/sizes/reserve" "$run/second" \
  --out "$run/report"
```

The verification and reporting commands return a nonzero status for a set containing any electrical failure. Read the summary to distinguish measured failures from incomplete work. Add a separate `--run` for each further group of sizing trials. The two size searches above reproduce the primary and alternate choices. The archive also contains the results of the follow-up trials.

HSPICE runs the shared benches at each corner. For difficult DC solves, `--dc-controls` changes the Newton settings. With `--ngspice-range`, ngspice runs the Magic op-amp DC range sweep on the same 21 input points. The `range_simulator` column records this choice. DC reduction opens capacitors and eliminates internal resistor junctions while retaining all transistor terminals. For regulator loop-gain checks the zero-volt probe interrupts the upper divider arm, or the common sensing gate where the circuit uses active or lead feedback. The OTA clamp check extends the original input sweep when the null or compression point is absent. It requires agreement between both solver settings and coarse and fine grids.

Unzip `blocks.zip` to a new directory and pass it as `--library` to recheck the archived finalists. To rebuild a single GDS, pass its `plan.json` to `anakim-layout --replay` for a released size or to `.venv/bin/python benchmarks/size_analog.py --trial PLAN --out NEW_DIRECTORY` for a local size. Both paths check the GDS digest. Decks, raw measurements, logs and licensed intermediate files stay in the local output tree.
