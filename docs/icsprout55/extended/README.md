# ICsprout55 on the extended Anakim release

**All 70 released ICsprout55 topologies passed GDS readback, KLayout DRC and LVS** on [Anakim 19ddc9e](https://github.com/ShenShan123/Anakim-main/tree/19ddc9e7a7137fb84c9959a2d38ae7e72e78bcfe). Calibre also reported zero violations across 673 upstream block rules on each compact layout. This is a separate study from the [fixed 46-layout release](../README.md).

[Compact index](index.csv) · [KLayout summary](summary.json) · [Calibre checks](calibre.json) · [Released sizes](sizes.csv) · [Sizing endpoints](extremes.csv) · [Paired RC simulations](../../agents/interfaces.md#reproduce-the-55-nm-edit)

## Coverage

- All 42 categories have a representative. The 24 additions include switch banks, two RF adaptations, LDOs and analog front ends. Of the original 46 compact layouts, 43 retained their GDS hashes. New sizing rows changed the selected design IDs for `miller_2stage`, `tg_hold` and `tg_mux`.
- The [released-size sweep](sizes.json) audited 50,655 design IDs and grouped equal physical inputs into 41,630 combinations. All 41,630 passed GDS readback, DRC and LVS. All 650 [endpoint combinations](extremes.json) also passed. The finer 55 nm grid has widths from 200 through 1,000 nm in 10 nm steps. The sweep uses the two transistor models' measured device curves and checks the release hashes before expanding a family's grid. The original pilot width grid remains in use for other families.
- Both short-wire and refined builds passed for all 70 selected sizes. Refinement shortened 34, of which eight kept all pin locations and access rectangles. The [movement study](../../agents/interfaces.md) explains the comparison.
- The [agent worker](../../agents/electrical.md) can run Calibre with StarRC or Quantus and paired HSPICE or Spectre simulations on MOS-only physical cores. Full RC measurements in this study cover `ota_5t` and `folded_cascode`. The other physical checks make no performance claim.

The [block boundary](../../scope.md) keeps winding models and fixture terminations external. In `ai_rx_coupled` the new coupling capacitors and gate bias resistors remain on chip. In `ai_tx_match` the matching and trim capacitors remain on chip. The 100 MΩ midpoint bleed in `series_hold_bank` is drawn. The 1 GΩ convergence aid in the separate `series_hold` sampler remains external.

## Repeat the checks

Set `ANAKIM_ROOT` to the extended checkout above. Use the [project setup](../../../README.md#setup). Each output directory must be fresh.

```bash
set -e
mkdir -p build
ics=$(mktemp -d build/extended55.XXXXXX)
.venv/bin/anakim-layout --pdk icsprout55 --all --jobs 6 --out "$ics/compact"
.venv/bin/anakim-layout --pdk icsprout55 --all --jobs 6 --short-wires --out "$ics/short"
.venv/bin/anakim-layout --pdk icsprout55 --all --jobs 6 --refine-wires --out "$ics/refine"
.venv/bin/python -m benchmarks.agent_interfaces --pair "$ics/short" "$ics/refine" --out "$ics/interfaces.csv"
.venv/bin/python -m anakim_layout.verification.sweep --pdk icsprout55 --extremes --jobs 10 --out "$ics/endpoints"
.venv/bin/python -m anakim_layout.verification.sweep --pdk icsprout55 --released-only --jobs 16 --out "$ics/sizes"
```

For the optional Calibre check, set `ICS55_ROOT` to the [pinned kit](../../commercial/README.md#extract-icsprout55-interconnect). The upstream check omits chip edges and density. The results cover individual blocks and do not establish full-chip signoff.

```bash
.venv/bin/python -m benchmarks.icsprout55_drc --pdk-root "$ICS55_ROOT" --library "$ics/compact" --out "$ics/calibre"
```
