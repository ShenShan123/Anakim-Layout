# SKY130 layout comparison with ALIGN before common-centroid placement

The [updated comparison](centroid.md) evaluates the current placement, routing and extracted input parasitics. This page records the earlier mirrored baseline, reproducible with `--mirror-only`.

**Anakim used 26.1% less area across the six OTA cases where both tools passed DRC and LVS.** ALIGN placed the four-finger input pairs with coincident centroids. Anakim placed each input pair as two reflected groups and routed both inputs to the block edge.

This comparison uses the [ALIGN 0.9.8 release](https://pypi.org/project/align-analoglayout/0.9.8/) and the [official ALIGN SKY130 PDK at 3da43f0](https://github.com/ALIGN-analoglayout/ALIGN-pdk-sky130/tree/3da43f0c22a4d6e2314a6bd4682ff938bb01a0ea). The [results](comparison.csv) distinguish original Anakim designs from the ten controlled comparisons. The area percentages apply only to the controlled cases.

![The same four-finger five-transistor OTA rendered at equal scale, showing the two input gate nets and their finger order](ota_5t.svg)

In this example both layouts passed. Each colored bar is a gate channel connected to IP or IM. The bottom strips show their left-to-right order. The drawing includes selected GDS layers within the physical mask bounds.

## Controlled comparison

Five MOS-only OTA schematics were each tested with two and four fingers per transistor. The tools received the same connections, named ports and dimensions. Gate length was 150 nm. The input, mirror and tail sizing variables were 840, 1,260 and 1,680 nm per finger. The benchmark sets Anakim’s gate-to-contact clearance to 90 nm at this shorter gate length, preserving the 170 nm local-interconnect gap. These are experimental sizes, separate from the released design IDs. The production process settings are unchanged.

| Topology | Fingers per MOS | Anakim µm² | ALIGN µm² | ALIGN DRC markers |
| --- | ---: | ---: | ---: | ---: |
| ota_5t | 2 | 105.92 | 204.54 | 0 |
| diode_load | 2 | 101.88 | 204.54 | 8 |
| symmetric_mirror | 2 | 174.26 | 204.54 | 0 |
| folded_cascode | 2 | 190.47 | 302.98 | 4 |
| telescopic | 2 | 186.62 | 205.17 | 6 |
| ota_5t | 4 | 133.91 | 204.54 | 0 |
| diode_load | 4 | 128.81 | 204.54 | 0 |
| symmetric_mirror | 4 | 224.48 | 231.72 | 0 |
| folded_cascode | 4 | 242.37 | 379.53 | 2 |
| telescopic | 4 | 240.40 | 313.91 | 0 |
| **Both DRC and LVS clean** | **6 cases** | **1,007.78** | **1,363.81** | **0** |

All ten Anakim layouts passed DRC. Both tools passed all ten LVS comparisons, including per-finger sizing and counts. The four ALIGN layouts with markers had implant, metal spacing or well violations. The area comparison uses the sums of unrounded areas only for the six mutually clean cases. One default routed result per case was evaluated. Different constraints, seeds, placements or fixes could change the outcome.

### Matching and routing

KLayout traced IP and IM through the metal stacks to the gate channels on the actual GDS. Statistics below include all ten LVS-matched cases, split by finger count. The gate centroid is the area-weighted center of the channel rectangles on that input net.

| Input pair metric | Anakim, 2 fingers | ALIGN, 2 fingers | Anakim, 4 fingers | ALIGN, 4 fingers |
| --- | ---: | ---: | ---: | ---: |
| Exact left–right gate reflection | 5/5 | 5/5 | 5/5 | 0/5 |
| Coincident gate centroids | 0/5 | 0/5 | 0/5 | 5/5 |
| Median centroid separation (µm) | 4.80 | 0.86 | 6.40 | 0 |
| Median combined input metal area (µm²) | 5.62 | 1.18 | 7.48 | 2.16 |
| Median input metal area mismatch | 5.56% | 0% | 5.83% | 44.52% |
| Both input nets reach the mask boundary | 5/5 | 0/5 | 5/5 | 0/5 |

Reflection tests whether the IP gate polygons map exactly onto IM under reflection about a vertical line. A common-centroid arrangement can use a different symmetry, as the four-finger example shows. ALIGN’s four-finger arrangements had smaller centroid separation and greater input metal area mismatch. Anakim’s guards and edge access and ALIGN’s power grid and internal pins also affect the footprint and routing.

Metal area is the sum of merged areas on local interconnect and the four routing metals used by the two flows, measured separately for each input. Mismatch is the absolute area difference divided by the mean of the two areas. The CSV also gives contact and via counts and the nearest distance from each input's metal to the mask boundary. These geometric measures cannot establish offset, parasitic balance, gain, noise or yield. A useful next experiment would place the inputs in a common-centroid pattern while retaining Anakim's edge access, then measure extracted input capacitance and resistance.

## Released designs

Anakim uses 500 nm gates and per-finger widths of 600, 750, 900, 1,100, 1,400, 1,800, 2,300 or 3,000 nm. None of those widths is divisible by the [210 nm pitch](https://github.com/ALIGN-analoglayout/ALIGN-pdk-sky130/blob/3da43f0c22a4d6e2314a6bd4682ff938bb01a0ea/SKY130_PDK/layers.json) enforced by [ALIGN's SKY130 primitive generator](https://github.com/ALIGN-analoglayout/ALIGN-pdk-sky130/blob/3da43f0c22a4d6e2314a6bd4682ff938bb01a0ea/SKY130_PDK/gen_param.py#L137-L149). The generator also requires an even NF. The harness preserves every released width and finger count.

Anakim generated and passed DRC and LVS for all 11 sampled SKY130 release IDs. Stock ALIGN stopped on the width check for the five OTAs, `cmos_driver` and `ag_quench`. Four flat array netlists reached the 300-second limit during topology identification. They were `linear_deg_41`, `shunt_series_63`, `string_tree_7b` and `flash_preamp_6b`. These are timeouts under the stated settings, with no measured area. No exact release pair produced comparable GDS in this experiment. No GF180MCU comparison was run.

## Reproduce

Run from the repository root with the project’s test and sweep extras installed, KLayout on PATH and the dataset available. Keep ALIGN in a separate Python 3.10 environment. The saved comparison used KLayout 0.29.12 and the Python KLayout bindings 0.28.17.post1.

```bash
uv venv --python 3.10 build/align-env
uv pip install --python build/align-env/bin/python align-analoglayout==0.9.8 mip==1.15.0 numpy==1.26.4
git clone https://github.com/ALIGN-analoglayout/ALIGN-pdk-sky130.git build/align-sky130
git -C build/align-sky130 checkout 3da43f0c22a4d6e2314a6bd4682ff938bb01a0ea
.venv/bin/anakim-layout --all --out build/released
.venv/bin/python benchmarks/compare_align.py --library build/released \
  --align build/align-env/bin/schematic2layout.py --pdk build/align-sky130/SKY130_PDK \
  --jobs 6 --mirror-only --out build/compare
```

The [benchmark](../../benchmarks/compare_align.py) translates the physical circuits into flat SPICE and supplies VDD and VSS declarations. It runs ALIGN with four placement candidates, seed zero, one default routing and a 300-second per-case timeout. It reads the primary `*_0.gds`. Physical dimensions include the actual device, well, guard, contact, routing and supply masks. They exclude annotation polygons such as ALIGN's outline layer 104. The CSV reports the full unfiltered GDS bounding box separately.

Both tools use the same bundled DRC deck on original GDS. For LVS only, the harness flattens both layouts, restores the schematic top name and makes a temporary copy of the project LVS deck accepting port text on every used routing layer. This allows supply labels above metal 1. The process masks and the original schematic, finger and pin checks stay unchanged. Each run retains the input SPICE, original layouts, raw logs, rule reports and extracted netlists under the chosen output root.
