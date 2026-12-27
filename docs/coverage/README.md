# Verification across all 33 circuit classes

All **3,833 DUTs** in the checked Anakim inventory passed block DRC and LVS at a selected size and at the mixed sizing endpoints. The release has 1,704 topologies. Another 2,129 SKY130 building blocks had registered DUTs and no published design IDs at the time of this audit. The process counts below reflect the two layout technologies supported here.

| Inventory | Classes | Selected layouts passing DRC and LVS | Design IDs | Distinct inputs read back | Endpoint layouts passing DRC and LVS |
| --- | ---: | ---: | ---: | ---: | ---: |
| SKY130 published | 33 | 1,704 | 269,492 | 181,641 | 10,228 |
| GF180MCU published | 24 | 202 | 251,468 | 163,616 | 4,220 |
| SKY130 previews | 8 | 2,129 | — | 136,256 | 8,516 |

The columns overlap. Selected layouts can also be endpoints. Readback checks the GDS hierarchy, labels, transforms, gate geometry and passive records. The two deck columns count KLayout checks. The [expanded grid](../parameters.md) of 23,100,236 possible published inputs has only partial DRC and LVS coverage.

## Physical evidence

- The [published index](../expanded/index.csv) and [summary](../expanded/summary.json) cover one ID for each process and topology. Regeneration reproduced all 1,906 GDS files byte for byte. The audit compared the source hashes with the release manifests, checked pins and device counts against the flattened schematics, and inspected the KLayout reports.
- The [sizing table](sizing.csv) lists distinct released inputs and all combinations of minimum and maximum sizes for each topology. Width and its allowed multiplicity form one axis. A separate LVS replay matched the ordered GDS hashes in all 2,054 endpoint batches. The in-process KLayout extractor also passed the 128 `miller_2stage` endpoints across both processes.
- The [preview table](templates.csv) and [summary](templates.json) cover the 1,100 nm NMOS and PMOS preview of each building block. Readback exercised all 8 × 8 width combinations per DUT. For the four endpoints per DUT, batches combined isolated blocks for DRC and compared each block against its own schematic for LVS. After two DUTs changed, `blk_at_0801` and `blk_at_0801_clock` passed the decks again on all 64 sizes each. Both tables record the final DUT hashes.
- The [passive checks](passives.json) tested 2,290 resistor and 182 capacitor values on both processes at 18 aspect ratios. All 88,992 plans met the 1% nominal tolerance. The largest error was 0.246%. These checks use the [physical scope](../scope.md) and process coefficients.
- KLayout 0.29.12 reported a match alongside explicit net pairing errors for three sensor-hub layouts. Both the standalone and batch runners now check the database, extracted netlist, log, top cell, pins and finger groups. For close resistor values they repeat ambiguous comparisons at **0.5%** resistance tolerance. The four selected layouts and 37 endpoint cases needing this stricter comparison all passed. The standalone builds retain the first comparison in `initial/`.
- Both processes rejected the deliberate spacing, width, enclosure, grid, connectivity, pin, body, finger and passive-value faults. The summaries record the control results separately from layout violations.

## Electrical results

The [follow-up optimization](../optimized/README.md) retained all 165 functional schematic cases for the same 57 representatives with three new released sizes. It also tested the LC stage with the control voltage held constant and with delayed pulses. The results below describe the original default selections.

Magic and ngspice completed [171 comparisons](representatives.csv) for all 57 class and process representatives at TT, SS and FF. **159 of 164 functional schematic cases retained function.** All five losses persisted with a [fourfold smaller maximum time step](refined.csv). These results use the [primary benches and extraction assumptions](../postlayout/families/README.md#coverage-and-interpretation).

| Design | Observed loss | Additional released sizes tested |
| --- | --- | --- |
| [SKY130 n_latch](n_latch.csv) | At TT and SS the 128 fF design fell to 334 and 285 mV decision margin. The minimum is 360 mV. | With only `cff` changed to 64 fF, the TT, SS and FF margins were 568, 495 and 619 mV. |
| [GF180MCU tg_mux](tg_mux.csv) | At SS the 1,300 nm design reached 266 mV maximum error, exceeding the 264 mV limit. | Keeping the same passives and increasing width to 1,600 nm reduced SS error to 225 mV. This size and all three larger widths passed every corner. |
| [SKY130 sky_at_1197](sky_at_1197.csv) | At SS and FF the absolute control gain fell to 0.00524 and 0.00569. The minimum is 0.01. At TT ngspice already disagreed with the release before extraction. | The two other IDs marked functional at every corner in the release also had either a replay disagreement or a post-layout loss. No sizing passed the full paired check. |

The schematic replay agreed with 170 of 171 released cases. The TT LC stage changed from nonfunctional in the replay to functional after extraction. The SKY130 clock-bank and tuning representatives were nonfunctional before and after extraction at all three corners. The comparison command exits nonzero for replay disagreements or losses. All three electrical issues above occurred on DRC- and LVS-clean layouts.

A separate [hierarchical flash check](sys_flash_edge_16.csv) exercised the corrected binding of ideal buffer sense nodes to their individual ladder taps. Both processes reproduced the release classifications and retained function at all three corners.

## Reproduce

Use the [generation commands](../../README.md#generate-and-verify), [parameter sweep commands](../parameters.md#repeating-a-sweep) and [simulation setup](../postlayout/README.md#run-the-checks). Use a fresh directory for each run. The default representative selection and saved library are unchanged. To repeat the representative simulations and build the two alternatives that passed all corners, run

```bash
.venv/bin/anakim-layout --out build/examples
.venv/bin/python -m anakim_layout.verification.postlayout \
  --library build/examples --representatives --jobs 6 \
  --sky130 "$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech" \
  --gf180mcu "$PDK_ROOT/gf180mcuC/libs.tech/magic/gf180mcuC.tech" \
  --out build/corners

.venv/bin/anakim-layout --topology n_latch --pdk sky130 \
  --design-id 846cedb6a4271ea60bedf2d6d796c9412201466351085f19c518ef08ce242cbd --out build/latch64
.venv/bin/anakim-layout --topology tg_mux --pdk gf180mcu \
  --design-id 7abffdf7e8e391c11dd92c6af2a0fa31a7a26592df32473b49d3185ab99fb1b5 --out build/mux1600
```

Use `--block build/latch64/sky130/comparator/n_latch` or `--block build/mux1600/gf180mcu/mux/tg_mux` in place of `--library build/examples --representatives` and change the simulation output directory to check either alternative.
