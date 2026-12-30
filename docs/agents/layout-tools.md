# What Anakim can borrow from Virtuoso Floorplan and CoLayout

**All four priorities have working examples and verification results.** Keep the straight router and single-row common centroid as the defaults. All 7,760 archived plans replayed with identical GDS and plan bytes. The [expanded check](local-routing.md#check-the-defaults) covers 7,835 layouts.

| Priority | Result |
| --- | --- |
| 1. [Pin and group locks](interfaces.md) | Of 329 shorter routes, 58 preserved every port. Locks apply during action selection, preview and independent replay. |
| 2. [Linked review and fault tracing](interfaces.md#review-nets-and-diagnose-faults) | The worker links terminals, masks, extracted loads and waveforms. Actual open, short and swapped-label controls exercise all five processes. |
| 3. [Local and stage routing](local-routing.md) | Fixed exits and M2, M3 and via obstacles passed on two processes. A stage repair changed one private flash net and kept 385 ports fixed. The worker rejected a stale action. |
| 4. [Matched rows and redundant vias](local-routing.md#fixed-size-measurements) | Alternating rows kept gate centers coincident and increased loading. Extra supply cuts reduced VDD path resistance and increased capacitance. Both experiments remain optional. |

## Original review

In 147 of 357 analog layout comparisons, all ports stayed on their original edges but at least one moved along the edge. Flag these moves before they break a connection to a parent block.

- **[CoLayout at 72dbe7a](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/README.en.md)** is a Windows editor. The designer defines regions and public pins. Its [agent API](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/docs/en/api.md) lets a client work inside one region. Its [routing algorithms](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/autoroute/builtin.py) include A* path search. The designer must enable agent access to the automatic router.
- **[Virtuoso Floorplan at 26bd88f](https://github.com/BlackieOnly/virtuoso-floorplan/blob/26bd88f22576a4be7d2716a1d0dad54e37979ea0/README.md)** uses a browser to review placement and wiring alongside the schematic. Its [workbench](https://github.com/BlackieOnly/virtuoso-floorplan/blob/26bd88f22576a4be7d2716a1d0dad54e37979ea0/docs/USER_MANUAL.en.md#L129-L170) gives an agent the selection, locks and layout context. The browser checks proposed moves. Its Auto Routing workflow relies on an agent to propose wiring.

I reviewed both projects' source and tests. All measurements below come from [Anakim at a9ebd80](https://github.com/ShenShan123/Anakim-Layout/tree/a9ebd8058acda1af71a7e2853d6aab70ab9ea68b). I did not run the external tools in Virtuoso.

## Original implementation priorities

| Priority | Source feature | Adaptation for Anakim | Effort |
| --- | --- | --- | --- |
| 1 | CoLayout [directional and fixed pins](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/regions/models.py#L19-L48) and Virtuoso Floorplan [block locks](https://github.com/BlackieOnly/virtuoso-floorplan/blob/26bd88f22576a4be7d2716a1d0dad54e37979ea0/plugins/virtuoso-floorplan/web/app.js#L1359-L1415) | Show every pin and group that moved. Allow the designer to freeze only the ones already integrated. | Small for reporting, medium for enforcement |
| 2 | CoLayout [physical paths through shorts](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/physical_connectivity.py#L641-L745) and Virtuoso Floorplan [schematic selection](https://github.com/BlackieOnly/virtuoso-floorplan/blob/26bd88f22576a4be7d2716a1d0dad54e37979ea0/plugins/virtuoso-floorplan/web/schematic.js#L41-L99) | Select a net in the circuit graph to highlight its routed shapes, contacts, extracted loading and available waveform. On a short, show the chain of touching shapes. | Medium |
| 3 | CoLayout [routing around obstacles](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/autoroute/maze.py) and [reserved pin exits](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/autoroute/port_escape.py) | Add a local routing option for fixed endpoints and blocked areas that the current straight tracks cannot accommodate. | High |
| 4 | Virtuoso Floorplan [alternating matched rows](https://github.com/BlackieOnly/virtuoso-floorplan/blob/26bd88f22576a4be7d2716a1d0dad54e37979ea0/plugins/virtuoso-floorplan/scripts/fp_lib.py#L137-L190) and CoLayout [via selection](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/layout_helpers/auto_vias.py) | Evaluate new device and interconnect geometry separately at fixed transistor sizes. | High |

### Pin and group locks

The [worker](worker.md) can already hold a port on the west or east edge. The [router](../../src/anakim_layout/routing.py) still repacks tracks and can move the connection vertically. Even an edit to a different net can move the upper row by changing the channel height.

1. Extend [candidate comparison](../../src/anakim_layout/agents/observations.py) with old and new edge, layer, coordinates and accessible metal for each port. Report changes to the block outline separately.
2. Let the user select a verified baseline and pin a port to a metal rectangle or allowed interval in that coordinate frame. Let them lock a [group](../../src/anakim_layout/plans.py) by identity, member cells, positions and orientations. Keep matched pairs and split devices together.
3. Filter direct conflicts in the [action menu](../../src/anakim_layout/actions.py). Catch indirect movement after rerouting and again on GDS readback before [promotion](../../src/anakim_layout/agents/jobs.py). Return the offending object and actual displacement. If no candidate fits, keep the baseline and report the unmet objective.

Keep these extra locks optional. Start by screening existing candidates. Measure how many candidates still improve wire length or electrical performance with the selected pins fixed. Add a solver for fixed tracks if too few survive.

### Review and routing

- **Make failures traceable.** Build on the [GDS and waveform views](media.md). Trace actual metal and via contacts for a short, or show disconnected components for an open. Keep planned net names separate from extracted connections. CoLayout's [tests](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/tests_lite/test_agent_connectivity.py#L53-L122) cover matching labels on disconnected shapes and crossing metals without a via. Exercise both against Anakim's [fault controls](../../src/anakim_layout/verification/controls.py). Local checks can guide repairs. Independent KLayout design rule checks (DRC) and layout versus schematic comparison (LVS) still decide physical acceptance.
- **Limit the router to the affected area.** Preserve the fast metal 2 trunks and metal 3 risers for ordinary blocks. For a blocked exit, reserve the landing, try an L or Z path, then use bounded A* search around obstacles. Restrict layers, vias and search steps. Retry [failed nets first](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/autoroute/reorder.py) and [validate candidate geometry](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/autoroute/validation.py) independently. Version 1 of the [plan format](../../src/anakim_layout/plans.py) reconstructs straight trunks and risers. Version 2 adds local paths.
- **Scale by stage.** CoLayout [limits edits by region](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/regions/constraints.py) and [tracks dependencies](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/scope_state.py). Start with a single stage of the [385-port flash array](array.md). Expose its boundary pins and blocked layers. Reject a stale proposal if the parent moved its interface. Check the entire block after combining stages because the channel is shared.

## Evidence from Anakim

### How often ports move

I compared the [archived analog study](../analog/layouts.csv) at identical design IDs with `--short-wires` and `--refine-wires`. I checked the 714 GDS files against the published hashes, verified the saved block results and matched each top-level label to `ports_nm`. This four-process study predates ICsprout55. It measured unconstrained optimization, so movement is allowed.

| Process | At least one edge change | All edges kept, at least one vertical move | Same edges and heights | Total |
| --- | ---: | ---: | ---: | ---: |
| SKY130 | 39 | 76 | 44 | 159 |
| GF180MCU | 11 | 33 | 22 | 66 |
| FreePDK45 | 21 | 14 | 31 | 66 |
| ASAP7 | 16 | 24 | 26 | 66 |
| **Total** | **87** | **147** | **123** | **357** |

The [per-layout results](port-movement.csv) list ports that switched to each edge and the signed change in height for ports that stayed on their edge. To reproduce, match the GDS label x coordinate to the west or east boundary inset by `tech.riser_end`. Measure y from the bottom of each GDS bounding box in nanometres. Subtract each pin’s short-wire y from its refined y. Of 2,159 ports, 160 switched edges and 773 moved along the same edge. These counts describe label locations. A width change can move the east edge, and even an unchanged label can have different nearby metal.

### What happens with all six sides fixed

I ran a fresh [worker session](electrical.md) for the GF180MCU [`ag_sau_cfcc` design](../analog/layouts.csv#L163). I fixed `IP`, `IM` and `OUT` west and `VDD`, `VSS` and `N12` east, with zero area growth. Of 16 nonzero `shift_upper` trials from −8 to +8 slots, eight met the area limit. Six of those eight moved a port. Those counts describe routed previews.

I verified three layouts with identical outlines. All passed GDS readback, DRC and LVS. The table shows the extracted output voltage span over 500–600 ns with a 0.5 ns maximum timestep. The limit is **66 mV** at each process corner. Lower is better.

| Layout | Channel wire (µm) | Ports moved | Typical (mV) | Slow (mV) | Fast (mV) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Short-wire baseline | 937.735 | 0 | 66.92 | 58.40 | 67.93 |
| Shift upper row right one slot | 935.095 | 0 | 66.35 | 53.97 | 67.46 |
| Combined edits | 899.515 | 4 | 48.39 | 43.83 | 50.33 |

The combined edits placed PMOS devices 2 and 4 next to each other, shifted the upper row right three slots and connected the bottom plate of C26 to `OUT`. They reproduced the archived refined GDS byte for byte. `OUT` moved down 1,700 nm. If the parent requires the original `OUT` location, none of the three layouts satisfies both requirements. Several changes occurred together, so the cause of the recovery remains open. Other layouts might pass with all six coordinates fixed.

I checked the [18 paired results](port-check.csv) at 2 ns and 0.5 ns against the raw schematic and extracted traces with [the benchmark reader](../../benchmarks/compare_analog.py). All schematic runs passed. The one-slot edit passed the typical corner by 0.04 mV at 2 ns and failed it by 0.35 mV at 0.5 ns. Keep the finer check for close results. The run used KLayout 0.29.12, Magic 8.3.720 and ngspice 36. The output window alone cannot establish loop stability.

## Further experiments

| Idea | Pilot and decision criterion |
| --- | --- |
| Alternate ABBA and BAAB across rows | [Virtuoso Floorplan](https://github.com/BlackieOnly/virtuoso-floorplan/blob/26bd88f22576a4be7d2716a1d0dad54e37979ea0/plugins/virtuoso-floorplan/web/physical-layout.js#L70-L113) splits devices into units and alternates which device occupies the outer sites. Anakim already generates two reflected halves. Try two rows on the four-finger `ota_5t` grid cases. Verify per-finger dimensions, source separation, gate centers, area, input loading and resistance. In the [existing study](../align/centroid.md), common-centroid placement improved capacitance matching in 16 of 19 comparisons but increased input loading. |
| Add redundant vias where space permits | [Virtuoso Floorplan](https://github.com/BlackieOnly/virtuoso-floorplan/blob/26bd88f22576a4be7d2716a1d0dad54e37979ea0/plugins/virtuoso-floorplan/scripts/oa_workflow.py#L247-L326) looks for intentional transitions. [CoLayout](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/layout_helpers/via_candidates.py) measures the entire via footprint. Anakim already [fills device cut arrays](../../src/anakim_layout/devices/geometry.py). The channel router draws one cut at each via site. Start with supply landings. Check both metal enclosures, nearby cuts and [capacitor plate restrictions](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/drc/mim_vias.py). Compare extracted resistance and capacitance before changing defaults. |
| Measure native parameterized cells | Extend the [static GDS round trip](../commercial/README.md) with [Virtuoso Floorplan’s terminal and plate measurements](https://github.com/BlackieOnly/virtuoso-floorplan/blob/26bd88f22576a4be7d2716a1d0dad54e37979ea0/plugins/virtuoso-floorplan/scripts/pcell_calibrate.py) and [CoLayout’s process evidence](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/process_package.py). Compare origins, layer mappings, terminal rectangles and via dimensions with one local process kit. Keep process rules in [tech.py](../../src/anakim_layout/tech.py). A sampled dimension alone cannot establish a manufacturing limit. |
| Reuse reviewed examples | Combine [read-only layout import](https://github.com/BlackieOnly/virtuoso-floorplan/blob/26bd88f22576a4be7d2716a1d0dad54e37979ea0/plugins/virtuoso-floorplan/scripts/reverse_import.py) with [paired schematic and layout examples](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/colayout_lite/reference_cases.py). Index verified plans by circuit family, process, matching pattern and measured outcome. Suggest legal actions from similar designs and recheck each new candidate. Compare against [local search](evaluation.md) at equal budgets on held-out topologies. |

The via experiment needs room for new metal. In Anakim’s GF180MCU model, two 260 nm cuts with 360 nm spacing need 880 nm before enclosure. A 380 nm riser crossing a double-width 760 nm supply trunk cannot fit that row. A candidate would need to widen the landing and clear the neighboring tracks.

## What to keep

Use the existing [worker and journal](worker.md) for both interactive and automated edits. A browser can start as a viewer for the same candidate IDs, with drag gestures mapped to legal edits such as `swap_groups`. Keep commercial tools optional, the [schematic reference](../../src/anakim_layout/reference.py) independent, and every reported DRC marker blocking. All [7,760 released layouts](../release/README.md) passed block verification. Any new router should preserve default GDS hashes and prove its value on constrained cases through replay, physical checks and paired simulation where supported.

Both projects publish MIT licenses ([Virtuoso Floorplan](https://github.com/BlackieOnly/virtuoso-floorplan/blob/26bd88f22576a4be7d2716a1d0dad54e37979ea0/LICENSE), [CoLayout](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/LICENSE)). This review imports no third-party code. If code is adapted later, retain the applicable notices in [NOTICE.txt](../../licenses/NOTICE.txt) and check [dependency terms](https://github.com/zyc649/CoLayout/blob/72dbe7abbc76f9e52b5dd4b5fea4eab4e350f49e/docs/en/licensing.md) separately.
