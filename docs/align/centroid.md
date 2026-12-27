# Common-centroid inputs and extracted matching

**All 19 common-centroid layouts passed DRC and LVS and had coincident input gate centroids.** Extracted capacitance mismatch improved in 16 of the 19 comparisons with mirrored placement. The extra connections increased input loading, and some blocks grew. Use `--mirror-only` to compare the two arrangements at the same sizing.

![Equal-scale SKY130 five-transistor OTA layouts. Teal shows IP, orange shows IM. The strips below each GDS show input gate order.](centroid.svg)

These are three routed versions of the same four-finger SKY130 OTA. The colors trace the two input nets from their labels to the actual gate channels. The eight boxes under each view show gate order. All three layouts passed the same physical checks.

## SKY130 at the ALIGN comparison sizes

The [original comparison](README.md) used five OTA schematics with 150 nm gates, at two and four fingers per device. Only the four-finger designs qualify for the new placement. The five four-finger results below use identical transistor dimensions and connectivity across generators, including the experimental 90 nm gate-to-contact setting for these short gates in Anakim. Each matching or loading entry is a median across the five layouts.

| Measurement | Mirrored | Common centroid | ALIGN 0.9.8 |
| --- | ---: | ---: | ---: |
| DRC clean | 5/5 | 5/5 | 4/5 |
| LVS clean | 5/5 | 5/5 | 5/5 |
| Gate centroid separation (µm) | 6.40 | 0 | 0 |
| Input metal area mismatch | 5.83% | 0.31% | 44.52% |
| Input capacitance mismatch | 7.96% | 1.79% | 20.60% |
| Mean gate path resistance mismatch | 0.118% | 0.094% | 2.850% |
| Mean input parasitic capacitance (fF per port) | 2.88 | 3.83 | 1.87 |
| Mean input-to-gate resistance (Ω) | 359.5 | 457.7 | 741.0 |
| Both inputs reach a block edge | 5/5 | 5/5 | 0/5 |
| Total footprint for four mutually clean cases (µm²) | 727.60 | 805.94 | 954.72 |

On the four clean comparisons, common-centroid placement used **15.6% less area than ALIGN** and **10.8% more than mirrored placement**. ALIGN's four-finger `folded_cascode` had two DRC markers. The table includes that LVS-matched case in the matching statistics and excludes it from the footprint comparison. The area sum for all five Anakim layouts increased 11.1% from mirrored placement. ALIGN used internal input pins and a different power grid. The results describe the specific generated layouts and settings.

## Released process dimensions

These twelve additional test cases use the six OTA schematics including `source_degenerated`, 500 nm gate length and four fingers per input. The SKY130 sizes are 3,000 nm per input finger, a 1,400 nm mirror and a 2,300 nm tail. GF180MCU uses 3,400, 1,600 and 2,600 nm respectively. Mirrors and tails use one finger. These are grid tests, separate from released design IDs.

| Process and arrangement | Total area (µm²) | Median C mismatch | Median R mismatch | Median mean C (fF) |
| --- | ---: | ---: | ---: | ---: |
| SKY130 mirrored | 1,543.30 | 4.24% | 0.125% | 3.97 |
| SKY130 common centroid | 1,633.53 | 2.32% | 0.072% | 5.75 |
| GF180MCU mirrored | 2,904.54 | 7.57% | 0.488% | 4.96 |
| GF180MCU common centroid | 3,044.54 | 3.65% | 0.507% | 6.56 |

The combined footprint grew 5.2%. Median resistance mismatch increased slightly on GF180MCU. Capacitance mismatch increased on the SKY130 grid `diode_load`, the GF180MCU grid `symmetric_mirror` and the short-gate `telescopic`. The [measurements](centroid.csv) give each input's values for all 43 generated layouts.

Exactly two of the 1,890 designs selected for the [release sweep](../expanded/index.csv) met the split criteria. Both have 14 fingers per input, with seven fingers in each group. The other 1,792 blocks in the earlier sweep retain their GDS hashes. The 96 additional system layouts have no mirrored baseline. The selected design IDs are fixed by the release ranking.

| Released SKY130 block | Mirrored area (µm²) | New area (µm²) | C mismatch before → after | R mismatch before → after |
| --- | ---: | ---: | ---: | ---: |
| `ota_5t` | 388.09 | 405.17 | 9.12% → 0.98% | 1.898% → 0.083% |
| `source_degenerated` | 498.55 | 590.64 | 4.46% → 2.72% | 0.367% → 0.083% |

## Placement, routing and checks

The matcher requires a differential pair with complementary gate names, equal polarity, body, finger count and per-finger width. An even count of at least four allows two equal groups per device. Each reflected half contains one group from each device. The resulting order is ABBA, with a possible bias or tail device on the common axis. The placer compares nested and adjacent arrangements by routed area and wire length. Shared sources use a continuous diffusion strip within each half, with a source region at the split even when the groups have an odd number of fingers. Degenerated pairs retain independent sources and diffusion. Other matched devices keep whole-device reflection.

The router uses two gate risers per input on these pairs. It offsets unequal horizontal spans with different riser lengths, while retaining the packed tracks and rail positions. It can exchange equal-width neighboring tracks to reduce the difference in parallel wire lengths next to each input. Both inputs remain accessible at the edge. GDS readback checks the reflected half cells and their terminal access. The benchmark independently traces the IP and IM nets in KLayout and measures the area-weighted centers of their gate channels.

Magic reads the flattened GDS so that well and active shapes from different cells are interpreted together. The extractor checks for feedback, the selected technology, total MOS count and every input gate path. It sums each input's substrate and incident coupling capacitances with all other nodes held fixed. This excludes intrinsic transistor model capacitance. For resistance it uses Magic's distributed `extresist` network. The solver grounds the input port, computes effective resistance to each gate separately with the other terminals open and averages over the fingers. Pair mismatch is the absolute difference divided by the mean of the two values. The measurements do not determine gain, offset, dynamic loading, noise or yield.

## Extract a verified block

A working Magic installation and matching open_pdks technology files are required only for extraction. The commands below assume Magic is on PATH and the compiled technology files are under `$PDK_ROOT`. Use `--magic` to supply another executable. The extraction directory must be new.

```bash
.venv/bin/anakim-layout --pdk sky130 --topology ota_5t --out build/ota-cc
.venv/bin/python -m anakim_layout.verification.pex \
  --block build/ota-cc/sky130/ota/ota_5t \
  --tech "$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech" \
  --out build/ota-rc
```

The extractor checks the verified GDS checksum. It takes IP and IM by default, or two gate port names via `--inputs`. The output includes `pex/inputs.json`, `pex/rc.spice`, Magic's extraction files, script and log. To compare the old placement, run the generator with `--mirror-only` and use separate directories.

## Reproduce the benchmark

Use the [ALIGN benchmark setup](README.md#reproduce) to create the release library and ALIGN GDS. The saved run used [Magic 8.3.720](https://github.com/RTimothyEdwards/magic/tree/d77f505d1c34b54948a9eb507b32aa5bb7d5914a) and [open_pdks at 196b1cb](https://github.com/RTimothyEdwards/open_pdks/tree/196b1cb35212a08ab2c52bf293dd96154a9e8b7d) with the SKY130A and GF180MCUC technology files and default ngspice extraction style. The harness repeats the KLayout checks and measures all three variants with the same extraction settings. Omit `--align-run` for the two Anakim variants alone.

```bash
.venv/bin/python -m benchmarks.compare_centroid \
  --library build/released --align-run build/compare \
  --sky130 "$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech" \
  --gf180mcu "$PDK_ROOT/gf180mcuC/libs.tech/magic/gf180mcuC.tech" \
  --out build/centroid-study
```

The [benchmark script](../../benchmarks/compare_centroid.py) writes `comparison.csv` and keeps the inputs, raw verification evidence and extracted networks for each case.
