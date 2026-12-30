# ICsprout55 layouts

The [extended release](extended/README.md) adds 24 topologies and a finer width grid. See the [interactive layout worker](../agents/interfaces.md) for verified editing and full RC simulations on two ICsprout55 OTAs. The results below describe the fixed release.

**All 46 released ICsprout55 topologies passed GDS readback, KLayout DRC and LVS.** All 46 also passed 673 upstream Calibre design rule checks per block. The process covers all 42 Anakim categories. Adding `--refine-wires` reduced total channel wire from 64.576 to 58.915 mm across the same 46 design IDs.

[Layout index](index.csv) · [KLayout results and negative controls](summary.json) · [Calibre results](calibre.json) · [HSPICE measurements](measurements.csv)

## Generate a layout

Use the [project setup](../../README.md#setup) and an Anakim checkout with `icsprout55` rows in both phases' `cells.csv`. The generator uses the bundled process data and KLayout decks. The upstream checkout and commercial tools are optional.

```bash
mkdir -p build
run=$(mktemp -d build/ics55.XXXXXX)
.venv/bin/anakim-layout --pdk icsprout55 --topology ota_5t --out "$run/ota"
.venv/bin/anakim-layout --pdk icsprout55 --category ota opamp bandgap ldo --out "$run/analog"
.venv/bin/anakim-layout --pdk icsprout55 --all --jobs 6 --out "$run/all"
```

Omit `--all` for 42 representatives. The four analog families have two topologies each. Use the [index](index.csv) for a specific `--design-id` or [replay](../agents/replay.md) a saved plan.

The five-transistor OTA measures 8.84 × 10.32 µm at the selected size. The two PMOS devices share the upper n-well. The NMOS input pair flanks its tail device below. Blue and orange show the two routing metals, and white squares mark connections between them.

<img src="ota.svg" width="380" alt="ICsprout55 five-transistor OTA rendered from the verified GDS"/>

## Process and limits

Anakim uses the [ICsprout55 v2 preview kit](https://github.com/openecos-projects/icsprout55-pdk/tree/c8af27462417697b366abfd0d438295e0a8517e6) at 1.2 V. The generator targets standard-threshold `nm1p2_svt_lp` and `pm1p2_svt_lp` with a drawn gate length of 100 nm. It preserves the released width of each finger and places the shapes on a 5 nm grid.

- The [stream map](https://github.com/openecos-projects/icsprout55-pdk/blob/c8af27462417697b366abfd0d438295e0a8517e6/techfile/icsprout55.layermap) assigns the active, implant, well and routing masks. The gate flares at its contact. The implant covers both ends of the gate. A separately biased NMOS bank uses an opening in NW1 inside a deep n-well with dedicated taps.
- P+ poly strips use salicide below 2 kΩ and a salicide block at 2 kΩ and above. The [nominal model](../../src/anakim_layout/tech.py) uses the separate `rppo` and `rpposab` coefficients from the [upstream LVS variables](https://github.com/openecos-projects/icsprout55-pdk/blob/c8af27462417697b366abfd0d438295e0a8517e6/pv/LVS/ICsprout_CalLVS_55LLULP1233_REV1_0_OS.lvs). The upstream two-terminal blocked device declaration references the unblocked coefficients, so its resistance annotation can differ.
- Parallel M2 and M3 strips keep individual plates at most 8 µm wide. Opposite buses connect each plate outside the overlap. The nominal area estimate uses the [typical dielectric stack](https://github.com/openecos-projects/icsprout55-pdk/blob/c8af27462417697b366abfd0d438295e0a8517e6/techfile/ict/ICsprout55_TYP.ict) with the 0.9 linear shrink. Layer 250/1 records capacitor overlap for the block extractor. This estimate omits fringe capacitance and has no foundry MOM device equivalence.

The [KLayout deck](../../src/anakim_layout/verification/decks/icsprout55.drc) checks the generated layers through M3. KLayout LVS compares against the independently flattened `dut.sp` and checks finger counts, port names and nominal passive values within 1%. The [physical scope](../scope.md) excludes external devices, full-chip integration and signoff.

## Verification

All [3,345 distinct released physical inputs](sizes.csv) from 3,712 design IDs and all [470 endpoint combinations](extremes.csv) passed the block checks. See the [released size summary](sizes.json) and [endpoint summary](extremes.json). The endpoint sweep mixes minimum and maximum sizes across independent parameters.

```bash
.venv/bin/python -m anakim_layout.verification.sweep --pdk icsprout55 --released-only --jobs 6 --out "$run/sizes"
.venv/bin/python -m anakim_layout.verification.sweep --pdk icsprout55 --extremes --jobs 6 --out "$run/extremes"
```

The [optional Calibre check](../../benchmarks/icsprout55_drc.py) uses the upstream 1233 OS DRC deck, sets the GDS path and disables only chip-edge and density checks. Set `ICS55_ROOT` to the pinned PDK checkout. The recorded run used Calibre 2022.2 and KLayout 0.29.12.

```bash
.venv/bin/python -m benchmarks.icsprout55_drc --pdk-root "$ICS55_ROOT" --library "$run/all" --out "$run/calibre"
```

The 470 endpoint layouts also passed Calibre DRC in 38 small arrays. Large artificial arrays triggered the rule for narrow metal beside an empty region larger than 2 mm². Splitting those arrays kept every block's masks unchanged and left the rule enabled. Check this spacing again after integration.

For the two MOS-only OTAs we also ran the upstream Calibre LVS deck. We set the top cell, GDS and CDL paths, and mapped the NMOS and PMOS names in the independent reference to the two SVT model names. Both reports returned `CORRECT`. The remaining blocks use the project's nominal passive comparison.

## Simulation

The [StarRC and Quantus checks](../commercial/README.md#extract-icsprout55-interconnect) add extracted wire resistance and capacitance for the two MOS-only OTAs. The earlier eight-bench study below uses nominal devices.

All 24 paired HSPICE cases passed at TT (25 °C), SS (125 °C) and FF (−40 °C). They cover `ota_5t`, `folded_cascode`, `miller_2stage`, `nested_miller`, `dual_pnp`, `shunt_trim`, `pmos_feedback` and `pmos_input`. Each schematic measurement matched the corresponding release value. For example, at TT the `dual_pnp` reference was 0.40785988 V in the schematic and 0.40785963 V with the drawn passives.

The [comparison](../../benchmarks/icsprout55_sim.py) reads each MOS finger, resistor strip and plate overlap from the GDS and restores the bench's external devices on both sides. Both runs use the pre-layout model section. This checks nominal devices and connectivity. Wire resistance, parasitic capacitance and stability margins remain unverified. HSPICE reported suppressed warnings inside protected model blocks.

Install the `simulation` and `sweep` extras and put HSPICE on PATH. The run used W-2024.09-SP1. With `--prepare` you can generate the decks separately, run `hspice -i deck.sp -o result` in each deck directory, and use `--collect` with the same paths to verify the inputs and read the measurements.

```bash
.venv/bin/python -m benchmarks.icsprout55_sim --library "$run/all" --models "$ICS55_ROOT" --out "$run/hspice"
```
