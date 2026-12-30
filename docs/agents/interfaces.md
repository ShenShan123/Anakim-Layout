# Keep pins and device groups in place

**Lock the connections the parent block needs before searching.** Of 329 verified layouts with shorter wiring, 58 preserved every port. In a separate ICsprout55 folded-cascode session we kept three ports and the PMOS group fixed and saved 3.55 µm of wire. The extracted output load increased by 0.099 fF. A designer who also needs the original output location should reject this edit.

[Interactive folded-cascode review](folded.html) · [Replayable plan](folded-plan.json) · [Paired RC measurements](ics55-rc.csv) · [427 layout comparisons](interfaces.csv)

Download the HTML file and open it locally. It contains the masks, device connections, extracted coupling and measured output waveforms. Select a net or a terminal, then switch between TT, SS and FF. The file works offline.

## Choose an interface

Use the [worker](worker.md) on any of the five processes. In a first session, inspect the compact or short-wire candidate with `views:[]`. Read the group IDs in `groups` and pin coordinates in `interface.ports`. Start a fresh session at the same design ID and port sides with the desired constraints. The worker resolves the locks against the specified baseline, verifies that baseline first and records its GDS hash. Reopening the session preserves these choices.

All interface measurements use **integer nanometres from the lower-left corner of the actual block**, as if each layout were placed at the same origin in its parent. `interface.outline.origin_nm` gives that corner in GDS coordinates. Add it to a point before using the worker's `point_nm` query. A change of width can move an east pin even at constant height.

| Optional field in `constraints` | What must stay fixed |
| --- | --- |
| `lock_baseline` | Choose `short` (default) or `compact` as the reference and default search parent. Both baselines use any specified `port_sides`. |
| `fixed_ports` | List of names. Preserve the edge, layer, label coordinates and local access rectangle. |
| `port_windows_nm` | Map a name to an inclusive `[low_y, high_y]` at the original x, or a rectangle `[left, bottom, right, top]` that the pin metal must cover. Both preserve edge and layer. Use one rule per port. |
| `locked_groups` | List of group IDs. Preserve each member's cell, position, reflection, rotation, row and plate binding. A lock includes the matched partner and all occurrences of a split device. |
| `routing_keepouts` | List of objects with `layer` and `rect_nm`. Block positive-area overlap by top-cell `met2`, `via2` or `met3` shapes on the selected layer. Edge contact is allowed. Include any required clearance in the rectangle. |

Port access is the M2 metal under the label, clipped horizontally to one process riser end on each side. A parent via still needs its own enclosure and spacing checks. Keepouts screen channel shapes only. Device-internal polygons are outside this check. To repair a violation, enable [local routing](local-routing.md) when starting the session.

For example, this request holds the OUT landing on the selected five-transistor OTA and reserves a small part of the lower row against channel vias.

```json
{
  "op": "start",
  "pdk": "icsprout55",
  "topology": "ota_5t",
  "design_id": "030d61c2eae68c186314a1de82af63ff489d6b0e55f41deb953770aa2db87558",
  "constraints": {
    "fixed_ports": ["IP"],
    "port_windows_nm": {"OUT": [8480, 4860, 8840, 5010]},
    "routing_keepouts": [{"layer": "via2", "rect_nm": [0, 0, 500, 500]}]
  }
}
```

The menu omits direct conflicts. A manual request for one returns `rejected`. A valid action can still move other pins or groups when the rows and tracks are repacked. The routed trial then reports `violations` with the offending net or group and measured change. Conflicting trials cannot enter evaluation or promotion. A fresh physical replay measures the GDS again. If the requirements cannot be met, `best` stays null. A physical `fallback` can violate the requested constraints.

Use `compare` with `images:false` for the structured `movement` report. It lists every port, all changed groups and the two outlines. Deltas are candidate minus parent. Locks always refer to the original baseline, even on a later branch.

## Review nets and diagnose faults

```bash
.venv/bin/python -m anakim_layout.agents.review --session "$session" --out "$run/review.html"
```

Choose `--candidate ID` for a specific stored GDS. The default is the best candidate or the physical fallback. Pan, zoom and toggle layers. Selecting a device shows its schematic terminals. Selecting a terminal highlights the corresponding channel metal and devices. The review shows extracted loads and a waveform only when the session has the matching evidence. Long traces retain the minimum and maximum sample in each displayed bin. Scoring uses the full data.

For structured results, use `inspect` with a candidate ID, `net:"OUT"`, `connectivity:true` and `views:[]`. The result links schematic terminals, planned routing, available RC probes and recorded transient voltages. Physical components are computed from rectangular top-cell M1 through M3 wires and cuts. Same-layer touching metal connects. Different metals require the intervening cut. Labels never join shapes.

To diagnose a modified copy, add `--diagnose path/to/copy.gds` to the export command and choose a fresh output file. This compares actual metal against the session's expected endpoints. An open highlights separate components. A short highlights a path through touching metal and cuts. The copy is marked unchecked and gets no simulation results from the reference. This local check cannot trace a fault through device internals. Independent KLayout DRC and LVS still determine physical acceptance.

## Reproduce the 55 nm edit

Use the [commercial setup](../commercial/README.md#extract-icsprout55-interconnect) with the [extended dataset](../icsprout55/extended/README.md). The two runs below use the same released sizing. The first reconstructs the saved result and checks physical correctness. The second runs the worker search and paired electrical checks.

```bash
mkdir -p build
run=$(mktemp -d build/interface.XXXXXX)
session="$run/worker"
.venv/bin/anakim-layout --replay docs/agents/folded-plan.json --out "$run/replay"
export ANAKIM_EXTRACTOR=starrc ANAKIM_SIMULATOR=hspice
.venv/bin/python - "$session" <<'PY'
import sys
from anakim_layout.agents import Session

s = Session(sys.argv[1])
start = s.request(dict(
    op="start", pdk="icsprout55", topology="folded_cascode", electrical=True, views=[],
    design_id="0faa119eb9b64256c3fe3f57470cc743f94f14979687aaf506512e50fa43daa4",
    constraints=dict(max_area_growth=0, fixed_ports=["IP", "VDD", "VSS"],
                     locked_groups=["a65650f12f8ed22a6e43e930736b3adfc86bd19072f215d7fae477d2a5772b27"])))
assert start["status"] == "pass", start
parent = start["best"]
edit, = [a for a in start["actions"] if a["action"] == "set_bank"]
trial, = s.propose(parent, [edit])["trials"]
assert trial["status"] == "routed" and not trial["violations"], trial
child = trial["candidate"]
assert s.evaluate(child)["qualified"]
assert s.promote(child, parent)["promoted"]
print(s.compare(parent, child, images=False)["movement"]["ports"]["OUT"])
PY
.venv/bin/python -m anakim_layout.agents.review --session "$session" --out "$run/review.html"
```

The edit placed the NMOS pairs adjacent to each other. The 14.34 × 10.37 µm outline and the lower PMOS group stayed fixed. IP, VDD and VSS kept their access metal. OUT moved up 1,750 nm, IM moved down 700 nm, BP and BN moved down 350 nm, and BIAS changed edges. The new layout passed KLayout and [all 673 upstream block rules](folded-calibre.json).

| Checked result | Baseline | Edit | Fresh confirmation |
| --- | ---: | ---: | ---: |
| Channel wire (µm) | 163.125 | 159.575 | 159.575 |
| OUT load (fF) | 2.3342 | 2.4334 | 2.4334 |
| Extracted TT transconductance (µS) | 6.561605 | 6.562493 | 6.562493 |
| Extracted SS transconductance (µS) | 4.533046 | 4.533303 | 4.533303 |
| Extracted FF transconductance (µS) | 12.254210 | 12.257549 | 12.257549 |
| Extracted TT bandwidth (kHz) | 991.204 | 990.959 | 990.959 |

The objective minimized wire subject to the locks, area limit and electrical qualification. Every corner cleared the OTA functionality threshold of 1 µS. The small gain changes do not establish a performance improvement. The [measurements](ics55-rc.csv) include a separate Quantus and Spectre session for `ota_5t`. All twelve pairs reproduced their released schematics and retained function with distributed interconnect. Each extraction used typical interconnect and the released device corners. The checks used Calibre 2022.2, StarRC W-2024.09-SP3, HSPICE W-2024.09-SP1, Quantus 25.1.0-p047 and Spectre 25.1.0.367.isr9.

The measurements were recomputed from the saved DC, AC, supply and pulse tables. Both simulators warned about protected model blocks. HSPICE also flagged the large inductor that [clamps the output at DC](../../src/anakim_layout/verification/ota.py). The [extraction notes](../commercial/README.md#extract-icsprout55-interconnect) cover StarRC's unused device layers and the optional Quantus properties file.

## How often does a shorter route fit?

The [screening study](interfaces.csv) compares existing verified `--short-wires` and `--refine-wires` layouts at the same design ID. It combines the [357 original analog pairs](../analog/README.md) and [70 ICsprout55 pairs](../icsprout55/extended/README.md). The last two columns count shorter routes. The OUT column uses only circuits exposing a port named OUT.

| Process | Pairs | Shorter | OUT fixed | All ports fixed |
| --- | ---: | ---: | ---: | ---: |
| SKY130 | 159 | 138 | 69/138 | 16 |
| GF180MCU | 66 | 52 | 26/52 | 7 |
| FreePDK45 | 66 | 50 | 27/50 | 13 |
| ASAP7 | 66 | 55 | 35/55 | 14 |
| ICsprout55 | 70 | 34 | 5/12 | 8 |
| Total | 427 | 329 | 162/307 | 58 |

Screening the saved proposals shows which edits fit. It does not measure how many more a constrained search could find. To repeat the measurement, point the [driver](../../benchmarks/agent_interfaces.py) at paired verified libraries. It checks both GDS hashes, plan hashes and physical results and rejects unpaired design IDs.

```bash
.venv/bin/python -m benchmarks.agent_interfaces \
  --pair "$analog/short" "$analog/refine" --pair "$ics/short" "$ics/refine" \
  --out "$run/interfaces.csv"
```
