# Qualifying a layout with paired simulations

## Worker setup

Use Magic for SKY130 and GF180MCU or [commercial RC extraction](../commercial/README.md#extract-icsprout55-interconnect) for ICsprout55 MOS-only cores. FreePDK45 and ASAP7 support physical sessions. Missing extraction support leaves electrical goals unmet. All electrical sessions require the same setup on the worker and its subprocesses.

### SKY130 and GF180MCU

Follow the [post-layout setup](../postlayout/README.md#run-the-checks), including the simulation extra, the adjacent Anakim source checkout and the released model cards. Select a headless Tcl build of Magic with `extresist`. Set `ANAKIM_SIMULATOR` to `ngspice` (default), `hspice` or `spectre`. The worker uses `MAGIC` and the selected simulator variable (`NGSPICE`, `HSPICE` or `SPECTRE`) if set, or searches `PATH`. The selection and tool versions are pinned when the session starts. It looks under `$PDK_ROOT/{sky130A,gf180mcuC}/libs.tech/magic` for the compiled technology. For a standalone installation set `ANAKIM_MAGIC_TECH` to a directory containing the corresponding `.tech` files and includes. Set these variables on the worker before starting a session and keep them fixed.

### ICsprout55

Set `ICS55_ROOT` to the pinned v2 checkout and load the [licensed tools](../commercial/README.md#setup). Select `ANAKIM_EXTRACTOR=starrc` or `quantus` and `ANAKIM_SIMULATOR=hspice` or `spectre` before starting the worker. The ICsprout55 defaults are StarRC and HSPICE. Unset `ANAKIM_EXTRACTOR` to switch back to Magic for the other kits.

The worker checks the Calibre LVS result, extracted netlist, technology files, model cards and simulator evidence. A core with drawn resistors or capacitors lacks a verified device mapping for this extraction flow. The worker retains physical evidence and returns an inconclusive electrical result. A nominal KLayout extraction cannot satisfy a worker electrical objective.

See the [folded-cascode example](interfaces.md#reproduce-the-55-nm-edit) for a full session. For both extractors, the wire graph retains each segment for simulation. The port load in fF sums the capacitances between the selected resistively connected net and other nets, including supplies. It excludes capacitance between segments of the same net. Each corner uses the same typical RC network with the corresponding device cards and temperature.

## Choose conditions and limits

For the [mux example](pilot.md), require TT, SS and FF, limit the maximum error to 25 mV at every corner, and minimize its worst extracted value with a 1 µV tie tolerance.

```bash
mkdir -p build
run=$(mktemp -d build/mux-electrical.XXXXXX)
export OPENBLAS_NUM_THREADS=1
.venv/bin/python -m anakim_layout.agents --session "$run" <<'JSON'
{"version":1,"op":"start","topology":"tg_mux","pdk":"sky130","design_id":"000698e3c1dc3ba2e4ad5fde8c2f60623228dc79c11e1d432e6146819e177986","corners":["TT","SS","FF"],"limits":{"max_error_v":{"max":0.025}},"objective":[{"metric":"max_error_v","goal":"min","tolerance":0.000001}],"views":[]}
JSON
```

Use metric names from the [OTA](../postlayout/results.csv) or [family](../postlayout/families/) results without the `post_` prefix. Each limit is one inclusive `min` or `max` in the metric's native units. A positive signed margin is headroom. For a PA, `weakest_tone_v` is the smaller of the two wanted tone amplitudes within each corner. A maximization goal uses the smallest value across corners. For named ports present as nodes in Magic's `flat.ext`, `out_parasitic_ff`, `ip_parasitic_ff` and analogous metrics sum substrate and incident coupling terms with the other nodes fixed. Intentional MIM capacitance and intrinsic transistor capacitance are excluded.

`evaluate` with `stage="extraction"` reports a checked RC network and defers simulation limits. Use `stage="simulation"` for paired qualification. For a non-OTA transient bench, `refine=true` repeats the pair with a fourfold smaller maximum timestep. Use it on both finalists for a matched comparison. The underlying simulator can also retry both sides automatically after a timestep failure. Compare the actual selected steps in the evidence.

## Inspect evidence

Each independent attempt preserves its own logs. The stage directory contains `electrical.json`, plus the following artifacts under `<pdk>/<topology>/`.

- For Magic, `pex/` contains the extraction log, `flat.ext`, the Magic netlist and a mapping to named nodes. When a checked retry uses explicit lumping, `pex_lumped/retry.json` identifies affected nets and the reason. The session excludes those candidates by default. `distributed_nets` and `magic_nets` give separate coverage counts.
- For ICsprout55, `pex/extraction.json` identifies the extracted DSPF file, its checksum, the GDS checksum, RC corner, scale, device counts and wire counts. Review `lvs.rep`, `query.log` and `starrc.log` or `quantus.log`. The worker records `distributed_nets` and `total_nets`.
- `rc_graph.json` in the selected extraction directory records interconnect resistors in ohms and capacitors in fF as endpoint pairs with values. `coupling_ff` aggregates the terms whose two endpoints map to distinct circuit nets. Segment counts do not measure effective resistance.
- `<corner>/result.json` records the condition ID and release, schematic and extracted measurements. `<corner>/traces.json` identifies each selected raw table, its hash, axis, probes, step and measurement windows. Column zero holds the independent variable. `pre/` and `post/` hold simulator decks, logs and samples, under `refined/` when applicable.

The worker checks the standalone physical evidence before extraction and pins the GDS, release conditions, tool versions, compiled technology, model cards, scoring code and benches. Qualification requires reproduced schematic measurements under the [existing replay criteria](../postlayout/README.md#checks-and-limitations), functional schematic and extracted results, and the declared limits at every requested corner. Missing or inconsistent evidence is inconclusive. A measured violation fails. Physical qualification alone can provide a fallback while the electrical goal remains unmet.

## Reproduce the retrospective comparison

[Paired results](cohort.csv) · [Finer-step checks](refined.csv) · [Benchmark driver](../../benchmarks/agent_cohort.py)

The archived study joins the two comparison tables to the [release index](../release/index.csv) and [previous selections](../release/previous.csv) on PDK, topology, design ID and GDS SHA-256. Of 261 designs, 170 have exactly TT, SS and FF with reproduced functional schematics and no explicitly lumped nets. Of the 138 using the general planner, 38 belong to topologies represented on at least one of the original four processes. Reserving all 38 for development leaves 100 test designs across 63 topologies, with 38 SKY130 and 62 GF180MCU cases. These are previously published results, so the test measures retrospective performance.

**Short-wire refinement recovered 2 of the 14 failing designs and retained all 86 previous passes.** Both recoveries were on GF180MCU. The `ag_leung_nmcnr` FF output span fell from 337.31 to 23.45 mV against a 66 mV maximum. The `equalized_latch` SS decision margin rose from 636.06 to 695.94 mV against a 660 mV minimum. Two other designs regained a single corner each. All four changes persisted on fresh plan replays with fourfold smaller maximum transient steps.

| Measured evidence | Compact | Same-ID short-wire |
| --- | ---: | ---: |
| Standalone blocks passing DRC and LVS | 100/100 | 100/100 |
| Schematic replays reproduced and functional | 300/300 | 300/300 |
| Extracted failures on GF180MCU | 9 designs, 16 corners | 7 designs, 13 corners |
| Extracted failures on SKY130 | 5 designs, 11 corners | 5 designs, 10 corners |

The compact rebuild matched every archived GDS and paired measurement. Neither method used explicitly lumped nets. At FF on GF180MCU `rail_switch_2to1`, the schematic hit a timestep error at a 200 ps maximum. Both methods retried both sides at 50 ps and retained function. The same retry appears in the archive.

Channel wire decreased in 71 cases and tied in 29. Of the ties, 26 had identical GDS. Area decreased in 26 cases, increased in 22 and tied in 52. The worst measured margin decreased in 30 of the 71 wire improvements. On the 64-finger `interleaved_2to1`, saving 4,100 nm on GF180MCU and 2,680 nm on SKY130 reduced SS output voltage headroom by 0.504 and 0.398 mV respectively. Both versions remained functional. These measurements characterize the two starting layouts before agent search.

The runs used KLayout 0.29.12, gdstk 0.9.62, Magic 8.3.720, open_pdks `196b1cb`, ngspice 36 and Anakim `4cd4c64`. The compact sweep took 448 s with eight workers and the short-wire sweep 379 s with ten workers. The separate worker counts and machine load make those durations unsuitable for speed comparisons. The CSV records per-case elapsed seconds for layout, verification, extraction and simulation.

```bash
set -e
mkdir -p build
run=$(mktemp -d build/cohort.XXXXXX)
export OPENBLAS_NUM_THREADS=1
.venv/bin/python benchmarks/agent_cohort.py --rebuild --jobs 8 --out "$run/compact"
.venv/bin/python benchmarks/agent_cohort.py --rebuild --short-wires --jobs 10 --out "$run/short"
.venv/bin/python benchmarks/agent_cohort.py --compare "$run/compact" "$run/short" --confirm-changes --out "$run/pairs"
```

Omit `--rebuild` and `--compare` to write the split alone. Inspect `summary.json`, `index.csv`, `results.csv` and `drift.json` in each rebuild. The script treats expected losses of function as observations. Its exit status checks completeness and drift against the archive. The compact run compares the original GDS, extraction counts, all archived numerical pre/post measurements and functionality. The short-wire run checks the shared conditions, solver choices and schematic measurements. Each method independently rebuilds and verifies every design, including duplicates.

The paired CSV uses short minus compact deltas. Lost columns list failing corners, with empty cells for three functional pairs. A recovery requires all three extracted corners to regain function. A regression is any loss from a previously functional design. Different solver or lumping modes are marked incomparable. The margin is the smallest signed distance to a release threshold over all three corners. The rule suffix gives units. The benchmark expresses gains as output voltage at the bench stimulus and LSBs as volts at VDD/8. OTA gm remains in S and pump current in A. Margins are diagnostic within the same circuit. The original scorer decides function, including strict inequalities and the converter's positive power test.
