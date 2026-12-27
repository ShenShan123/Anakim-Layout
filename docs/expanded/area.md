# Matched placement and routed area

The total bounding-box area fell by **24.0%** across 1,794 blocks. The median block shrank by 6.7%. All 29 circuit classes in this comparison used less area in aggregate. The 112 newly released hierarchical blocks have no earlier layout in the baseline and are excluded from the percentages. The largest savings came from fitting resistors to the surrounding rows in linearizers and shunts and reducing the number of routing tracks in resistor DACs.

| Process | Blocks | Smaller | Larger | Previous area (µm²) | Matched area (µm²) | Reduction |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| SKY130 | 1,648 | 1,595 | 53 | 6,960,295.5 | 5,881,020.4 | 15.5% |
| GF180MCU | 146 | 131 | 15 | 9,652,650.6 | 6,749,775.2 | 30.1% |
| Both | 1,794 | 1,726 | 68 | 16,612,946.2 | 12,630,795.7 | 24.0% |

Pair constraints and routing can cost area in individual designs. The largest increase was 11.1% for SKY130 `source_degenerated`, where the two inputs have independent source diffusions and 14 fingers each. The bounded search keeps the symmetry constraints even when it finds a larger block. It does not establish a global minimum.

## Example from the GDS

![GF180MCU five-transistor OTA before and after placement. The vertical axis passes through the tail and bisects both the input pair and current mirror.](ota_5t.svg)

Both views use the same scale and released sizes. The drawing highlights the active areas, selected interconnect and access vias. In this GF180MCU `ota_5t`, M1 and M2 flank M5. The current mirror M3 and M4 shares the same axis at x = 7,260 nm. The left and right cells share a GDS definition with opposite orientations. The labeled IP and IM pins are on opposite ends of the same routing track.

## What the symmetry check means

The [matcher](../../src/anakim_layout/matching.py) recognizes pairs from terminal connectivity, input and branch names, common or resistively degenerated sources, cross-coupling and bias connections. It follows corresponding branches into active loads, cascodes and equal passive components. MOS pairs must have the same polarity, body, per-finger width and finger count. Repeated slices are matched separately. Devices without a recognized equal partner keep their specified sizes.

The 1,794 blocks with a previous layout contain 15,062 reflected pairs in 1,705 blocks. The remaining 89 blocks in that comparison had no recognized pairs. The table covers this fixed comparison group. The 112 system layouts add 2,996 pairs in 36 blocks, bringing the release total to 18,058 pairs.

| Assignment in `result.json` | Pairs |
| --- | ---: |
| `differential` | 3,078 |
| `cross_coupled` | 96 |
| `mirror` | 5,000 |
| `mirror_outputs` | 1,070 |
| `matched_load` | 2,670 |
| `matched_branch` | 2,445 |
| `passive` | 703 |

Each pair shares a row and has a vertical axis. Compact banks can nest several pairs on one axis. Larger banks may use separate local axes for independent stages. GDS readback checks the cell identity, transform, position and reflected MOS terminal vias. Tests also compare flattened polygons and reject a changed transform or missing access via. The SKY130 `ota_5t` and `source_degenerated` inputs use reflected AB and BA halves. The [common-centroid study](../align/centroid.md) traces their gate centroids and measures capacitance and resistance mismatch.

## Additional bank layouts

The [16 bank comparisons](banks.csv) use the same released design IDs before and after registering the new hierarchical systems. Grouping the selector, signal path and load by channel reduced their combined area from 16,749,931 to 5,691,468 µm² (66.0%). All 16 became smaller. The four sensor hub layouts kept 556 reflected pairs in total. These banks are outside the original 1,794-block comparison.

For the SKY130 104-channel sensor hub, adjacent ladder values made the default 1% LVS match ambiguous. Both versions passed on the same masks with a stricter 0.5% resistor tolerance. The runner retains the initial logs, extracted netlist and database under `initial/` and records the stricter deck hash in `result.json`. The [post-layout study](../postlayout/families/README.md) identifies a supply routing problem on this block.

## Reproducing the comparison

The [index](index.csv) combines the 1,794-block sweep with the 96-block system sweep and 16 additional bank checks. The final neighbor routing adjustment changed one selected GDS, SKY130 `source_degenerated`. Its separately verified result replaces the earlier one. All 1,890 design selections were checked against the updated dataset. Both sweeps used the same verification decks and passed their negative controls.

Use the [generation instructions](../../README.md#generate-and-verify) for the complete sweep. Join the [previous areas](baseline.csv) with the [new index](index.csv) by `pdk`, `topology` and `design_id`. The previous areas come from the preceding placer, including a run at released sizes for the 59 newly published topology and process pairs. The archived [original layouts](../../layouts/index.csv) cover 120 of the baseline blocks. The comparison uses each hierarchical top cell's bounding box, including routing, guard rings and wells. Dimensions are rounded to integer nanometres before multiplication. The totals sum separate blocks.

The new power-gate circuits include 20 Ω links on GF180MCU. A single low-resistance poly strip with contacts at opposite ends achieves 20.009 Ω, below the minimum resistance of the two-strip fold.

The intentional mask changes include reflected references, routing bars and riser spacing, substrate tap offsets, passive folds and plate dimensions, and interconnect. Tests compare ordinary transistor masks against the 120 archived designs after translating to the diffusion origin. The two common-centroid designs change gate bars, contacts, diffusion partitioning and local metal. Tests compare their channel dimensions and counts against the archive and separately verify the original masks in mirrored mode. The [verification summary](summary.json) identifies the decks and negative controls.
