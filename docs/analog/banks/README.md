# Fixed-size placement on 313 analog blocks

**The ASAP7 `ag_yan_az` op-amp now passes all 21 electrical limits at TT, SS and FF.** This brings the number of qualifying topology and process combinations to **83 of 395**. The [original archive](../qualification/README.md) retains its 82 passes and all 313 starting layouts. This study adds one verified replacement. The remaining 312 have no confirmed full pass.

[New GDS](asap7/opamp/ag_yan_az/ag_yan_az.gds) · [Replay plan](asap7/opamp/ag_yan_az/plan.json) · [DRC and LVS](asap7/opamp/ag_yan_az/result.json) · [Electrical report](asap7/opamp/ag_yan_az/performance.json)

## Physical results

Both runs started with the original sizing for each failed block, including the seven local designs with blank IDs. Both retained the circuit, bias, compensation, device cells and passive geometry. All 626 outputs passed KLayout DRC and LVS and reproduced byte for byte from saved plans.

| Search | Shorter routes | Total channel wiring | Area | Larger blocks | Blocks with moved ports |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original | — | 231,064.860 µm | 946,492.66 µm² | — | — |
| [Bank reordering alone](banks.csv) | 285 | 220,769.710 µm | 942,939.16 µm² | 0 | 210 |
| [Full wire refinement](full.csv) | 307 | 200,773.406 µm | 934,544.92 µm² | 27 | 301 |

A bank groups transistors sharing polarity and body potential inside one tap ring. The [placer](../../../src/anakim_layout/placement.py) can now exchange single transistors and matched pairs inside that ring. Each new order keeps paired devices adjacent and reflected. The original arrangement stays eligible. Up to four rounds of 256 reroutes compare actual channel lengths. The bank step rejects increases in routed area, total channel wire, aggregate wire excluding VDD and VSS, and the length difference between each differential pair's external gate nets.

Bank reordering alone reduced total wiring by **4.46%**. On the 256 layouts with IP and IM ports, their summed absolute wire-length difference fell from 661.303 to 454.232 µm. This measures geometry. It does not establish matched electrical delay.

The full `--refine-wires` search also changes row placement, capacitor orientation and port exits. It reduced total wiring by **13.11%**. Its earlier placement steps can spend up to 2% more area for shorter routes. Compared with the original archive, individual areas grew by up to 1.69% and the IP/IM difference increased on 77 blocks. Neither run locks port coordinates.

## Electrical results

The [corner table](corners.csv) covers **35 blocks** selected for investigation. Of 306 released IDs, two passed all limits before layout and 26 others lost basic function at one or more corners. The other seven blocks used local sizes and needed direct schematic checks. We ran the original schematics at these exact sizes and compared the archived masks, bank reordering and full refinement. The other **278** received physical checks only in this study.

| Stage | Functional corners out of 105 | Functional at all three | Passed all limits at all three |
| --- | ---: | ---: | ---: |
| Schematic | 93 | 28 | 2 |
| Archive | 56 | 8 | 0 |
| Banks | 59 | 7 | 0 |
| Full | 61 | 10 | 1 |

Full refinement restored three-corner functionality for ASAP7 `ag_peng_iac`, ASAP7 `git_tobi_ptat` and GF180MCU `current_sum`. They still missed electrical limits. FreePDK45 `ag_song_dacfc` lost TT functionality. SKY130 `pmos_feedback` gained FF and lost TT. SKY130 `lowpass_reference` still exceeded the 365 ns startup limit. These trials remain comparisons.

The [original limits](../qualification/limits.csv), nominal supplies, TT at 25 °C, SS at 125 °C and FF at −40 °C apply throughout. Missing readings preclude passing. The stage rows share measurements where GDS, circuit and sizing were identical. The `range_simulator` and `dc_controls` columns record the op-amp DC solver choices. The GF180MCU `ag_peng_iac` bank run used ngspice for the 21-point DC range sweep after HSPICE failed to converge. See the [extraction scope](../qualification/README.md#extraction-scope) for limitations.

### Recovering the ASAP7 op-amp

The archived circuit kept crossing the settling band at the end of the 10 µs observation window. An automatic 182.125 µm route also failed. We compared row orders, in-bank orders and metal widths using short transient screens, then ran the complete benchmarks on finalists. The [measured floorplan](../../../src/anakim_layout/config/floorplans.json) applies only at this sizing. It exchanges the two capacitors, reorders the upper row and transistors, and widens both supply trunks from 36 to 54 nm. The [control with the same placement and original trunk widths](supply-control.json) missed the SS phase and gain margins at 41.40° and 4.18 dB.

| Corner | Settling time, limit 1,620 ns | Phase margin, minimum 45° | Gain margin, minimum 6 dB |
| --- | ---: | ---: | ---: |
| TT | 31.46 ns | 87.21° | 13.29 dB |
| SS | 14.05 ns | 85.47° | 6.30 dB |
| FF | 180.47 ns | 89.15° | 28.84 dB |

The result occupies 377.53749 µm² versus 379.323945 µm² and uses 194.796 µm of channel wiring versus 203.859 µm. A fresh replay and repeat simulation reproduced the same GDS and electrical report. The ASAP7 model estimates distributed resistance and grounded capacitance on routed channels. It omits inter-wire coupling and treats device-local wiring as ideal. The 0.30 dB SS gain-margin headroom warrants further checking with full extraction.

## Reproduce

Use the [root setup](../../../README.md) with [Anakim revision 996aa0e](https://github.com/ShenShan123/Anakim/tree/996aa0ef7bc2a8211034ed4f77f3be4a4b44f407). The generator uses KLayout 0.29.12 and gdstk 0.9.62 for this comparison. Run from the repository root.

```bash
mkdir -p build
run=$(mktemp -d build/banks.XXXXXX)
design=ed87688185e1166f9ebf6c419f758a8a1535e1c5d7f92314c4cde8713bb434a4
.venv/bin/anakim-layout --pdk asap7 --topology ag_yan_az --design-id "$design" \
  --refine-wires --out "$run/amp"
block=asap7/opamp/ag_yan_az
cmp "$run/amp/$block/ag_yan_az.gds" "docs/analog/banks/$block/ag_yan_az.gds"
unzip -q docs/analog/qualification/blocks.zip -d "$run/archive"
.venv/bin/python benchmarks/refine_banks.py --library "$run/archive" --out "$run/banks"
.venv/bin/python benchmarks/refine_banks.py --library "$run/archive" --out "$run/full" --full
cmp "$run/banks/index.csv" docs/analog/banks/banks.csv
cmp "$run/full/index.csv" docs/analog/banks/full.csv
```

To check the op-amp again, use the [electrical setup](../qualification/README.md#reproduction) with HSPICE and the pinned ASAP7 cards. The shared command accepts the Magic and ICsprout55 paths for other processes.

```bash
.venv/bin/python benchmarks/qualify_analog.py --library "$run/amp" --out "$run/check" \
  --magic-tech "$ANAKIM_MAGIC_TECH" --icsprout55 "$ICS55_ROOT"
```

The amplifier uses Anakim's adaptation of CODA-Team's AnalogGym circuit. See the [source notices](../../../licenses/NOTICE.txt), [Anakim license](../../../licenses/Anakim.txt) and [AnalogGym license](../../../licenses/AnalogGym-BSD-3-Clause.txt).
