# An agent interface for verified analog layout

Start with the [bandgap tutorial](bandgap.md) to run a guided edit and check it with extracted interconnect. The [worker](worker.md) supports all five processes. See [interface locks and GDS fault tracing](interfaces.md) and [local routing](local-routing.md) for constrained edits. The proposal below records the original design.

**Design proposal.** Give the agent a verified starting layout and let it see what each edit changes. At each decision, pair the relevant layout images, layer views or waveforms with named objects, exact measurements and available actions. The agent identifies a spatial pattern, checks it against the underlying data, proposes a change and inspects the result. Anakim generates the geometry, verifies the result and keeps the best verified layout available through failures, restarts and budget limits.

The first engineering task is to **replay the exact routed plan and render it in a stable coordinate system**. A new floorplan search or an automatically recentered camera can hide the effect of moving one device. Build a Python library with a versioned JSON interface for CLI clients and media attachments for multimodal clients. A Model Context Protocol (MCP) server can expose the same operations later.

## Why one more move matters

In a [five-layout SKY130 mux experiment](pilot.md), we started from a released design, ran the built-in refinement and then branched three times. All five layouts passed block checks and retained function at TT, SS and FF.

| Change from the short-wire parent |  Area change | Channel wire change | OUT parasitic C change | Worst mux error change |
| --------------------------------- | -----------: | ------------------: | ---------------------: | ---------------------: |
| Shift upper row right one slot    | +1.281 µm² |            −680 nm |              +0.004 fF |             −0.43 µV |
| Shift upper row left one slot     |            0 |             +800 nm |              +0.002 fF |             −0.22 µV |
| Put CO's bottom plate on VSS      |            0 |             +800 nm |             −0.354 fF |            −42.11 µV |

The last two have identical area and total channel wire. Their electrical results differ. A wire-only filter would reject the best candidate for mux error. The [archived PA data](../release/radio.csv) show a larger consequence. At one design ID and SS condition, going from `trial` to `optimized` **increased** area and wire but lifted the weaker tone from 0.446 to 0.510 mV, clearing the 0.500 mV requirement.

![Aligned GDS crops show two via cuts swapping columns at CO. The extracted SS output rises by an average of 42.11 µV over the 11–12 ns measurement window.](mux-feedback.svg)

**Read the image, then query the connection.** Follow the left orange riser from CO's bottom plate. Before the edit, the white via connects it to OUT. After the edit, the riser crosses OUT without a via and continues to VSS. A model looking at metal overlap alone could report a short. A layer query at `(30800, 305)` nm finds the VIA2 cut only in the parent. The child's cut is at `(30800, 890)` nm. Confirm the plate binding and extracted connectivity, then compare the voltage traces. The [pilot](pilot.md#reading-the-visual-feedback) explains the measurements. This figure illustrates the proposed feedback using the saved layouts and simulations.

## What an agent can do today

Use the [existing CLI](../../README.md#generate-and-verify) in a new output root for each candidate. For example, compare the first two mux layouts at exactly the same sizing.

```bash
set -e
mkdir -p build
run=$(mktemp -d build/agent-example.XXXXXX)
id=000698e3c1dc3ba2e4ad5fde8c2f60623228dc79c11e1d432e6146819e177986
.venv/bin/anakim-layout --pdk sky130 --topology tg_mux --design-id "$id" --out "$run/base"
.venv/bin/anakim-layout --pdk sky130 --topology tg_mux --design-id "$id" --short-wires --out "$run/short"
```

Require a successful exit, clean `summary.json`, the expected row in `index.csv`, and matching evidence in `sky130/mux/tg_mux/result.json`. Read `routing_length_nm`, `mim_bottom`, ports and pairs from the block report. Use [paired simulations](../postlayout/README.md#run-the-checks) with `--block` per candidate for electrical comparisons. A single-topology run skips negative controls. The sweep runs them. `functional_corners` describes the schematic. `--optimized` can change the design ID, so keep it out of a fixed-sizing comparison.

We compared [`placement.plan`](../../src/anakim_layout/placement.py) with and without `short_wires` on the 139 [release representatives](../release/index.csv), holding archived sizes fixed. Of 107 using the general planner, 52 shortened the channel wire, 52 returned equal rows and channel, and 3 changed the plan at equal length. Another 32 used the dedicated array planner, which bypasses refinement. These are in-memory plan comparisons. Only the five mux layouts above went through fresh physical and electrical checks in this study.

## Proposed tool contract

The agent sends typed requests to a worker that owns the generator and verifier. Read-only queries can select points or image regions. Edits require named actions and object IDs. The worker never executes model-supplied code or accepts raw polygon patches, arbitrary output paths or agent-authored pass flags. Each candidate ID resolves to an immutable plan within one session. Responses include units, status, remaining budget and evidence. The names below are proposals.

| Operation    | Contract                                                                                                                                                                                                                       |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `start`    | Resolve topology, PDK and optional release ID once. Freeze constraints, objective, budget and tool versions. Generate and verify the baseline. Return an annotated overview and a linked circuit graph, or the blocking stage. |
| `inspect`  | Zoom into a net, group, marker or selected image region. Return layer views, cross-sections, measurements, matching object IDs and applicable actions.                                                                         |
| `propose`  | Take a parent ID and independent edits or bounded ranges. Validate, rebuild affected groups and reroute. Return estimates, changed nets and child IDs with preview thumbnails for shortlisted candidates.                      |
| `evaluate` | Run physical checks, extraction or paired simulations in prerequisite order. Attach marker crops on failure and traces when simulated. Poll long jobs with`inspect`.                                                         |
| `compare`  | Align parent and child images, highlight geometry and binding changes, and compare worst corners, margins and solver sensitivity. Offer a replay of the branch. Flag incomparable evidence.                                    |
| `promote`  | Replay a finalist in a fresh directory, recheck required evidence and atomically advance the session's best result if the declared policy allows it. Keep the prior candidate accessible.                                      |

For example, suppose the goal is to reduce worst-corner mux error without increasing area. Inspecting `OUT` shows that CO has `OUT` on its bottom plate, permits `VSS` there and sits opposite a movable upper row. The agent can test two ideas in a single request. IDs are illustrative. The deltas come from the [pilot](mux.csv).

```json
{"op":"propose","parent":"short","trials":[
  {"action":"shift_upper","slots":1},
  {"action":"set_mim_bottom","group":"CO","net":"VSS"}
]}
```

The first child exceeds the area cap and can be dropped before simulation. After evaluating the second, a comparison could return

```json
{
  "parent":"short","candidate":"plate","physical":"pass",
  "simulation":{"status":"pass","corners":["TT","SS","FF"],"worst":"SS"},
  "delta":{"area_um2":0,"routing_length_nm":800,"out_parasitic_ff":-0.35444,
           "worst_max_error_v":-0.000042109},
  "changed":{"mim_bottom":{"CO":["OUT","VSS"]}},
  "attachments":[{"id":"co-access","kind":"aligned_crops"},
                 {"id":"out-ss","kind":"waveform_delta","window_ns":[11,12]}],
  "next":"confirm_with_finer_timestep"
}
```

## Multimodal feedback at each decision

Send the model the actual image or selected frames alongside the JSON. A path alone is insufficient for a model without filesystem access. Start with a block overview. After an edit, send a matched pair of crops covering the changed region and the most relevant measurement. On a failure, prioritize the failing location. Let the agent zoom out for context, isolate layers, request a different projection or inspect the full trace.

| Question the agent needs to answer                | Evidence to show                                                                                                                         | How to use it                                                                                                                     |
| ------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| Where can a group move?                           | Top-down placement and routing images with whitespace, taps, wells, pins, routing tracks and locked symmetry axes                        | Select a whole group, query its allowed moves and check the resulting footprint and access.                                       |
| What caused a rule violation?                     | Marker crop in context, isolated offending layers and a clearance heatmap with the nearest edges marked                                  | Query the exact rule and distance, identify the affected group and try an allowed alternative. Rerun the deck.                    |
| Are matched devices seeing the same surroundings? | [Gate order and centroid views](../align/centroid.svg), reflected mask differences, via counts, neighboring wire lengths and spacing maps | Locate asymmetry, then measure path resistance and capacitance mismatch where extraction is available.                            |
| Do these crossing wires connect?                  | Layer-isolated masks, an exploded 3D stack and a vertical section through the selected via column                                        | Trace the conducting path layer by layer. Check exact cuts, enclosures and extracted net identities before changing routing.      |
| What is loading a sensitive node?                 | Linked schematic and layout highlights, per-net RC graph, coupling pairs, and[waveforms](../optimized/response.png) with scoring windows  | Select the node, inspect its neighbors and test a plate or routing change. Distinguish geometric estimates from extracted values. |
| When did the problem appear?                      | A short video or contact sheet of the parent, intervening edits and regression, with a fixed camera and synchronized scores              | Jump to the first changed frame, inspect its action and branch from the preceding verified layout.                                |

**Ground every observation.** Give each view an ID, candidate and source hash, evidence stage, layer list, legend, units and renderer version. For 2D include the viewport in integer nm and the pixel-to-layout transform. For 3D include the camera, object selection map and layer order. Use schematic vertical spacing unless a validated process stack supplies physical heights. Label any exaggeration. For a waveform record the corner, time axis, probe and raw trace. For video, map frames to candidate IDs and actions. Keep optimization steps distinct from simulated time.

For example, the agent can check the apparent crossing in the figure with a point query, then request a section through the same column.

```json
{"op":"inspect","candidate":"plate","point_nm":[30800,305],
 "layers":["met2","via2","met3"],"views":["crop","section_x","stack_3d"]}
```

A pixel selection must resolve through the stored view to exact shapes and object IDs. Here the query should return M2 on OUT, M3 on VSS and no VIA2 at the crossing. If multiple shapes overlap, list them by layer. If resolution hides a feature, zoom or query the geometry. Only confirmed IDs can be targets of an edit. Reject a selection from a stale view.

**Compare like with like.** Use the same physical bounds, orientation, scale, net colors and numeric ranges for both candidates. Show additions and removals per layer and separately flag changed net assignments on unchanged shapes. For a selected net, [`routing.Channel`](../../src/anakim_layout/routing.py) provides trunk span, width, riser endpoints and vias. Use [GDS connectivity tracing](../../benchmarks/compare_align.py) as a starting point for linking actual masks to nets. Label previews, GDS readback, extracted quantities and simulated results separately. A visual hypothesis can trigger a check. Only independent verification can establish legality.

## A plan the agent can change

Capture the winning groups and offset from `_search` and carry them through `_shorten` and `_characterized`. Save row membership and order, bank arrangement, passive variants and splits, plate bindings, upper offset, trunk settings and resolved routing decisions. Give groups stable identities based on hierarchy, members, body domain and occurrence. Split capacitors can reuse names. On replay, reconstitute cells from trusted process data, rerun the pinned router and compare resolved tracks, ports and GDS hash. Avoid mutating cached banks or cells.

| Start with these actions   | Enforced by the engine                                                                                                                      |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| Swap two groups on one row | Move tap banks and matched groups intact. Recompute well and cell clearances with`_join`.                                                 |
| Shift the upper row        | Require two occupied rows and an integer number of`tech.slot` steps from the parent's staggered offset. Bound the range.                  |
| Assign a MIM bottom plate  | Offer only existing terminal bindings from`_plate_options`. Update matched and split occurrences together.                                |
| Widen a trunk              | Offer bounded integer multiples for existing nets, preserve router minima and enforce matched settings where required. Reroute and recheck. |

Keep user-required matching, ABBA placement, body isolation, pins and boundary conditions fixed. The engine derives expected groups from the sized circuit and [matcher](../../src/anakim_layout/matching.py) before any trial. Compare them to the realized groups and readback. Checking only the pairs reported by a proposed plan cannot establish that every required pair survived.

In the first version, offer inspection and baseline generation for `linearizer`, `shunt`, `flash`, `rdac` and registered modules. They use `_array_plan` for 348 of 7,710 released topology/process pairs. Later add array-aware stage moves, alternative bank arrangements, passive shapes and port-side constraints with their own validators. Reject unsupported requests explicitly. Never silently drop a constraint or reinterpret a stale group ID.

## What counts as legal

A supported edit can still produce violations after routing. Keep physical legality, design constraints and electrical qualification as separate fields. A physically legal layout here means a **verified individual block** within [Anakim&#39;s physical scope](../scope.md). Foundry signoff, full-chip density and fill, and unmodeled effects remain outside that claim.

1. **Freeze the problem.** Record release phase, design ID, complete sizing and bias, source and graph hashes, PDK, model revision, ports, external elements, matching policy and requirements. Hold the DUT, [reference](../../src/anakim_layout/reference.py), checks, decks and scoring code read-only outside the agent's control. Changing sizes opens a separate comparison.
2. **Screen and route.** Validate targets, integer grid, bounds, group membership and required terminals. Enforce well and tap rules in the generator. Score the routed estimate for scheduling. Deduplicate canonical plans and identical emitted GDS under the same inputs.
3. **Verify the artifact.** Reuse [`build._generate`](../../src/anakim_layout/build.py), [GDS readback](../../src/anakim_layout/verification/parameters.py) and [standalone KLayout verification](../../src/anakim_layout/verification/klayout.py). Require a complete zero-marker DRC report, clean LVS against independently flattened `dut.sp`, expected pins, per-finger widths or fin counts, multiplicities, and passive tolerances. Preserve the existing stricter resistor retry and its evidence. Check actual dimensions, matching and port requirements against the session. Run [negative controls](../../src/anakim_layout/verification/controls.py) once per pinned process, deck, checker and tool combination before trusting results.
4. **Qualify for the requested use.** Physical-only sessions can stop here. For electrical goals on SKY130 and GF180MCU, bind Magic extraction to the verified GDS hash. Run [paired schematic and extracted tests](../../src/anakim_layout/verification/postlayout.py) under identical released conditions. Require successful schematic replay and all requested corner limits. Report fallback nets, extraction coverage and timestep. FreePDK45 and ASAP7 currently support physical evaluation only. An unsupported electrical requirement stays unmet.

Return `rejected` for an invalid action, `unchanged` for a no-op, `failed` for a measured violation and `inconclusive` for missing evidence or a tool error. Attach the stage, target, rule, marker bounds and nearby objects when available, expected versus actual values, relevant log paths and applicable alternatives. For example, an invalid plate assignment should return CO's two available nets. A DRC failure after trunk widening can suggest reverting that change. A timeout can be retried within budget. None of these advances the best result.

### Resume and rollback

Store an immutable session manifest and a journal under a fresh `build/<session>/`. Give each candidate its own root, parent ID, normalized recipe, observed deltas, evidence hashes, costs and failure records. Keep the selected views, object IDs, hypothesis and measured outcome together so a later agent can replay the comparison. The current CLI replaces its index, shared DRC groups are keyed by topology and the post-layout library expects unique designs. Use individual block runs for siblings.

On restart, load the best verified ID, outstanding jobs, tried recipes and remaining budget. Resume from any saved parent by creating another branch. Check that the incumbent ID is still current at promotion time so a late job cannot overwrite a better result.

Only reuse checks if the exact GDS, reference, expectations, tools, decks and process data match. For simulations also match design and condition IDs, models, testbench, extraction mode and solver settings. For a legacy `result.json`, regenerate with pinned inputs and require an identical GDS hash before enabling edits. Otherwise retain it as a read-only comparison. A GDS alone does not capture the decisions that created it.

## How to continue optimizing

Define hard requirements and objective order before the search. For example, preserve mux function at TT, SS and FF and keep actual area within 2% of the compact baseline. Minimize the largest extracted `max_error_v` across corners, then area, then wire. Other circuits need different metrics, such as the weakest required tone in a PA or input loading and mismatch in an OTA. Define an engineering tolerance per metric so small numerical changes can count as ties.

- Start with the compact baseline and same-ID short-wire results. Keep a physically verified fallback even when both miss an electrical target. If no candidate qualifies, return the unmet requirements and label the fallback accurately.
- Have the agent point to the suspected bottleneck, identify its objects, and predict which measurement should change. For example, after seeing two long parallel input routes, measure their overlap and coupling before choosing a move. Let deterministic code enumerate small ranges and reroute in batches. Keep distinct orders, plate bindings and routes even at equal footprint. The current `_floorplans` collapses equal dimensions and `_shorten` explores up to 1,024 trials from one seed.
- Spend checks on promising candidates and at least one alternative that tests a different electrical hypothesis. Keep separate sets of nondominated candidates at comparable evidence levels. A proxy estimate cannot displace a verified incumbent. Compare signed spec margins at each corner before optimizing softer preferences.
- Check the predicted change against the aligned views and measured deltas. If the route changed but the target metric did not, inspect a different contributor. Branch from a previous parent after a regression. Stop at the declared target, exhausted actions, improvement tolerance or budget. Confirm borderline improvements with a finer step when supported. Return the recipe, verified GDS, visual comparison, alternatives, measured trade-offs and stopping reason.

A starting budget **to test**, beyond common baselines, is 128 routed trials, 8 standalone physical checks, 3 extracted candidates with paired TT/SS/FF runs and 1 fresh confirmation of the selected candidate. Reserve that confirmation up front. Charge failed attempts and bound wall time. A geometric objective can omit simulation. These counts are tunable, and the mux pilot used its own five-candidate protocol.

Budget media separately. Render only shortlisted trials, cache views by source and rendering settings, and request high-resolution tiles or video when they answer a specific question. Use fixed-angle images for clients without native 3D support, indexed keyframes for clients without video, and structured shape measurements for text-only clients.

## Implementation and evaluation plan

| Milestone                           | Deliverable and exit test                                                                                                                                                                                                                                                                                                                         |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1. Replay and 2D views              | Separate plan selection from emission in[placement](../../src/anakim_layout/placement.py) and [layout](../../src/anakim_layout/layout.py). Preserve all 139 representative hashes and replay the five pilot hashes. Render the same crop twice, check its transform against GDS, and locate both CO vias in each variant.                           |
| 2. Agent tools                      | Add typed actions, visual selection, candidate isolation, per-net summaries, resumable jobs and structured errors. Test mirrored instances, ambiguous overlaps, stale targets, broken pairs, invalid widths, wrong pins or fingers and missing reports. Test cancellation, cache invalidation and concurrent siblings.                            |
| 3. Search and richer views          | Add deterministic local search, layer sections, 3D views, trace comparisons and branch video. Test the mux crossing,`ota_5t` for ABBA, `n_latch` for paired passives, the PA for trunk widths and a flash array for exclusions. Check each frame against its saved candidate. Confirm that no failed or incomplete candidate can be promoted. |
| 4. Measure the agent's contribution | Compare compact, same-ID short-wire, seeded random search, deterministic local search and agent-guided search. Give the search methods identical starting designs, actions, physical and simulation budgets and time limits. Repeat seeds and account for rendering and inference costs.                                                          |
| 5. Expand coverage                  | Add specialized array controls and new constraints after the general planner works. For shared generator changes run[parameter extremes](../parameters.md), representative controls on all four processes and a full release sweep. Review intentional mask differences separately from trial results.                                             |

**Measure the value of each modality.** Hold model, numerical evidence, candidate menu and budgets fixed. Compare structured data alone with the same data plus aligned 2D images. Then add 3D sections, waveform plots or branch video one at a time. Test whether the agent selects the correct net and layer, distinguishes crossings from contacts, and finds the edit that introduced a regression. Track verified improvements per unit time and cost, including image tokens and retries. Keep richer views where they improve decisions.

**Retrospective benchmark.** Join the [OTA](../postlayout/results.csv) and [other family](../postlayout/families/results.csv) comparisons to the [release index](../release/index.csv) by design ID, topology, PDK and GDS hash. Of 261 layouts, 170 have exactly TT/SS/FF, all schematic replays reproduced and functional, and no explicitly lumped nets recorded. Of those, 138 use the general planner. Assign every topology that is a representative on any PDK to development (38 layouts). The other 100 span 63 topologies, with 38 SKY130 and 62 GF180MCU cases. Historically, 14 lost function on 27 corners and 86 retained it. Rebuild the baselines under the evaluation environment and report any drift.

Measure recovery on the 14, regressions on the 86, false acceptances under independent replay, physical pass rate, worst-corner margins, area, wire, time and cost per verified improvement. Report unsupported actions, duplicates and timeouts separately. Require zero false acceptances. Compare paired outcomes per topology and report ties. The historical results are public. Reserve unseen topology families and sizings for a prospective test before claiming generalization. Use an LLM by default only if it improves outcomes over the deterministic method at comparable cost.

## Research behind the design

- [ALIGN&#39;s constraints](https://align-analoglayout.github.io/ALIGN-public/notes/const.html) name instances and nets and distinguish symmetry, ordering and alignment. [GLayout](https://research.google/pubs/human-language-to-analog-layout-using-glayout-layout-automation/) demonstrates a compact text representation and reports DRC/LVS on unseen four-transistor blocks. Use named objects and explicit capabilities.
- [Liu et al.](https://arxiv.org/html/2608.13767v1) used generator parameters, compact state and a design journal on two OTAs, with 31 extractions and 11 simulations per design. Their Bayesian optimization baseline used 31 simulations. Test the journal and scheduling independently under equal budgets.
- [AnalogLayoutWorld](https://arxiv.org/html/2611.16991v1) evaluates the final GDS in a fresh directory with trusted references. [DRC-Aid](https://arxiv.org/html/2607.22761v1) studies bounded repairs and backtracking on 60 standard-cell layouts. Use independent replay and actionable diagnostics while testing analog-specific constraints locally.
- [The Code Behind the Layout](https://arxiv.org/html/2610.38426v1) found that source edits passing a single sizing could break hidden configurations. Keep generator development in a separate reviewed workflow with family-wide regression checks.
