# FreePDK45 layouts

Use `--pdk freepdk45` with the [standard setup](../README.md#setup). The layout generator needs the Anakim releases and the KLayout executable. It includes the geometry and block checks, so a separate FreePDK45 installation is optional.

```bash
# Generate a released OTA with six fingers per input and a 150 nm PMOS mirror
.venv/bin/anakim-layout --pdk freepdk45 --topology ota_5t \
  --design-id 037cdbe12be96260ef456ad780da0392c7b54d294d5cc9aa498de90a8a6fee48 \
  --out build/freepdk45-ota

# Generate one sizing for every available FreePDK45 topology
.venv/bin/anakim-layout --pdk freepdk45 --all --batch-size 64 --jobs 6 --out build/freepdk45-all

# Check all combinations of minimum and maximum sizes
.venv/bin/python -m anakim_layout.verification.sweep --pdk freepdk45 --extremes \
  --jobs 14 --out build/freepdk45-endpoints
```

Open `build/freepdk45-ota/freepdk45/ota/ota_5t/ota_5t.gds` and the adjacent `result.json` for the first example. The two 800 nm input devices use the common-centroid placement. The 18 physical fingers include two single-finger PMOS devices and a four-finger tail.

## Coverage

The [release index](release/index.csv) has 211 FreePDK45 layouts, one per released topology, in 31 classes. The default run selects one per class. The [process overrides](../src/anakim_layout/config/process_representatives.json) select `ai_mixer` and `ai_cva` for the two classes where the usual example has no FreePDK45 sizes. Omitting `--pdk` includes every supported process that has a release row for the requested topology.

The [endpoint sweep](release/freepdk45-extremes.csv) checked 4,258 combinations, including mixed extremes. All passed GDS readback and the packaged KLayout DRC and LVS decks. The [summary](release/freepdk45-extremes.json) includes the deck hashes and deliberate fault results. The release has 251,756 design IDs that reduce to 163,831 distinct physical inputs. The endpoint sweep samples the full grid of 11,506,430 combinations.

## Masks and devices

Anakim uses the NMOS_VTG and PMOS_VTG models from [FreePDK45 1.4](https://github.com/baichen318/FreePDK45/tree/a75cb116a3efd1d3ae05b695285452e6ffbc7ca5/FreePDK45) with **100 nm gate length**. The eight pilot widths range from 150 to 800 nm per finger. The generator keeps each released width and multiplicity. It uses the 5 nm subset of the [NC State manufacturing grid](https://eda.ncsu.edu/freepdk/freepdk45/) that fits integer nanometres. A 65 nm cut spans 13 grid steps. Its edges sit 30 and 35 nm from the nominal center.

The [layer map](../src/anakim_layout/tech.py) follows the [base kit stream numbers](https://community.cadence.com/cadence_technology_forums/f/custom-ic-design/37021/layer-map-file-for-gds-transfer-to-virtuoso). Drawing layers use datatype 0. Named ports use text on metal 2.

| Shapes | GDS layers in order |
| --- | --- |
| Active, p-well, n-well | 1, 2, 3 |
| N implant, P implant, VTG | 4, 5, 6 |
| Poly, contact | 9, 10 |
| Metal 1, via 1, metal 2, via 2, metal 3 | 11, 12, 13, 14, 15 |
| Capacitor and resistor recognition markers | 250/1, 250/2 |

Each transistor bank has a tapped p-well or n-well with a coincident VTG mask. The extractor connects each body through the local well and its tap. Eighteen topologies bias some NMOS bodies independently of VSS. Treating disjoint p-wells as electrically distinct is a modeling assumption for these circuits. The kit has no deep n-well mask in this layer map, and these checks cannot establish physical substrate isolation.

## Nominal passives and verification limits

The passive models use [NC State's interconnect table](https://eda.ncsu.edu/freepdk/freepdk45/). The two recognition markers above are annotations for extraction. Neither is a fabrication mask.

- **Resistors** use folded poly with alternating metal 1 bridges. For a strip of marked length `L` and width `W` in nm and `n` parallel contacts at each end, the nominal resistance in ohms is `7.8 × (L + 75) / W + 16 / n`. The extra 75 nm reaches the facing contact edges. Strip widths of 80, 220, 500 and 1,060 nm take 1, 2, 4 and 8 contacts per end. This estimate omits bridge and routing resistance.
- **Capacitors** use the marked overlap of metal 3 over metal 2. A 120 nm dielectric with relative permittivity 2.5 gives about 0.18446 fF/µm². The upper lead connects directly and the lower via sits on a separate extension. The model omits fringe fields and coupling. Low capacitance density and high resistance targets can make passive-heavy blocks large.

The [80 block checks](../src/anakim_layout/verification/decks/freepdk45.drc) cover the grid, wells and VTG, active, implants, poly, contacts, wiring through metal 3 and marker containment. Separate banks observe 225 nm well spacing. The deck applies wide-metal spacing conservatively even on short runs. [LVS](../src/anakim_layout/verification/decks/anakim.lvs) compares the geometry-derived network against the independently flattened DUT, including named pins, finger groups and nominal passives within 1%.

These checks support research layouts. They exclude antenna ratios, upper-metal routing, density, substrate coupling, extracted electrical performance and foundry signoff. The optional Magic and ngspice adapters support SKY130 and GF180MCU only. The functional corner counts in the index come from the source schematics.
