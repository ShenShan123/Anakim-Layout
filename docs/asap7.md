# ASAP7 FinFET layouts

Use the [standard setup](../README.md#setup) with `--pdk asap7`. The generator includes the device geometry, process parameters and KLayout decks. The Anakim release supplies the sizing tables and model metadata. No external installation of the ASAP7 kit is required.

```bash
# Reproduce the default five-transistor OTA
.venv/bin/anakim-layout --pdk asap7 --topology ota_5t \
  --design-id 0002d35ecb7c616a4806499241a68a7b7a9ac5dd79c79d3d2a46a8b093e5eb3c \
  --out build/asap7-ota

# Run one representative in each of the 42 classes
.venv/bin/anakim-layout --pdk asap7 --jobs 6 --out build/asap7-examples

# Build all 220 published topologies at one released size each
.venv/bin/anakim-layout --pdk asap7 --all --batch-size 64 --jobs 6 --out build/asap7-all

# Sweep the endpoints of every physical sizing axis
.venv/bin/python -m anakim_layout.verification.sweep --pdk asap7 --extremes \
  --jobs 18 --out build/asap7-endpoints
```

The first command writes `build/asap7-ota/asap7/ota/ota_5t/ota_5t.gds`. The adjacent `result.json` records the released design ID, the original sizes, placement, port locations, GDS hash and verification results.

The [process-specific examples](../src/anakim_layout/config/process_representatives.json) select available ASAP7 designs for 13 classes where the usual example lacks an ASAP7 row. All 220 topologies passed GDS readback, DRC and LVS at one released sizing each. The 251,824 design IDs yield 163,946 distinct physical inputs. The [endpoint sweep](release/asap7-extremes.csv) verified all 4,298 combinations of minimum and maximum parameters, including mixed sizes. The complete parameter grid has 11,507,118 combinations.

## Reading the sizes

Anakim uses the RVT models in [ASAP7 r1p7](https://github.com/The-OpenROAD-Project/asap7_pdk_r1p7/tree/58d72c9d291e186a77468586ab0c43d8a21eda6a). Each gate is **20 nm** long. A MOS sizing variable specifies **fins per finger**. The pilot values are 1, 2, 3, 4, 5, 6, 9 and 12. An independent multiplier gives the number of parallel fingers. The OTA example above has 31 fingers.

| Device | Fins per finger | Fingers per device | Drawn channel height |
| --- | ---: | ---: | ---: |
| Each NMOS input | 12 | 14 | 324 nm |
| Each PMOS mirror device | 3 | 1 | 81 nm |
| NMOS tail | 5 | 1 | 135 nm |

The two inputs share source diffusion in mirrored AB and BA strips. Each half contains seven fingers from each input. Use `--mirror-only` to keep the two inputs on separate strips.

The block record has `size_unit` set to `fin`. MOS instances carry `nfin` and `fingers`. Each `lvs.fingers` entry gives polarity, fins per finger, gate length in nm and finger count before parallel reduction. The index counts fingers once per gate, regardless of its number of fins.

Across the 220 selected layouts, a separate measurement of the flattened GDS found 43,987 gate fingers and 238,641 fin crossings. Both counts matched the device records for every block. The check also verified the 54 nm and 27 nm alignment of the transformed gates and fins.

The independent DUT reader writes `NFIN` and `M` in `reference.cir`. KLayout's four-terminal MOS comparator uses `W` for the drawn ACTIVE height, equal to `NFIN × 27 nm`. The runner checks that conversion. Readback measures the actual fin stripes at every gate, and LVS reconstructs the gate area from the fin crossings. The extracted netlist can combine parallel devices. Both netlists are for physical comparison. The drawn height is not the electrical width of a BSIM-CMG device.

## Layout and checks

The [cell generator](../src/anakim_layout/devices/finfet.py) uses 1 nm database units at actual scale. The [design rule manual](https://github.com/The-OpenROAD-Project/asap7_pdk_r1p7/blob/58d72c9d291e186a77468586ab0c43d8a21eda6a/docs/asap7_drm_201207a.pdf) specifies the 7 nm FIN stripes on 27 nm pitch and 20 nm gates on 54 nm pitch. Each strip has two dummy gates and gate cuts at both ends. Gate access goes through LIG, while the source and drain terminals connect through SDT and LISD. V0 reaches metal 1. Metal 2 carries the terminal bars, horizontal tracks and port labels. Metal 3 connects the bars to the tracks.

| Shapes | GDS layers in order |
| --- | --- |
| WELL, FIN, GATE, GCUT | 1, 2, 7, 10 |
| ACTIVE, NSELECT, PSELECT, SDT | 11, 12, 13, 88 |
| LIG, LISD, V0 | 16, 17, 18 |
| M1, V1, M2, V2, M3 | 19, 21, 20, 25, 30 |
| Text, plate annotation, resistor annotation | 20/2, 250/1, 250/2 |

Drawn masks have datatype 0. RVT is the default threshold without a low-threshold or SRAM marker. The [DRC deck](../src/anakim_layout/verification/decks/asap7.drc) adapts the OpenROAD KLayout rules through M3 and adds checks for the generated devices and passive annotations. The [release index](release/index.csv) records 161 rule categories per ASAP7 block. The [endpoint summary](release/asap7-extremes.json) records the negative controls, including removal of a fin while leaving ACTIVE intact.

## Modeling limits

### Body connections

Each bank has local body taps with their own metal connections. PMOS banks use separate n-wells. For the 19 topologies with independently biased NMOS groups, a tapped WELL ring tied to VDD surrounds a local substrate tap, with outer substrate taps tied to VSS. The extractor treats the enclosed opening as a distinct body. The predictive kit provides no deep n-well mask to establish physical isolation below that opening.

### Passive estimates

The [nominal models](../src/anakim_layout/tech.py) use [Clark et al., Table II](https://pages.hmc.edu/harris/research/asap7.pdf#page=2). Folded M1 resistor bodies contribute 1.2 Ω per square. The nominal value omits bends, terminal vias and routing. These contributions can dominate a low-value resistor. Large resistance values can require millimetre-scale blocks.

M2–M3 overlap contributes about 0.6484 fF/µm² using a 39.6 nm gap and relative permittivity 2.9. This estimate omits fringe fields, the hard mask and coupling to adjacent wires. The 1% LVS tolerance applies to these geometry estimates.

### Verification scope

[ASAP7](https://asap.asu.edu/) is a predictive research kit. The checks cover block geometry and reference connectivity. They exclude foundry signoff, upper metal routing, full-chip fill and density, and post-layout performance. Magic extraction and ngspice replay remain available for SKY130 and GF180MCU. The functional corner counts come from the Anakim schematics.
