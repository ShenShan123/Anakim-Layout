# Evaluating layout decisions

## Review before implementation

The review started at revision `19a9457`. Plan selection, exact replay, a deterministic emitter and a fixed-camera SVG renderer were already in place. Four findings shaped the implementation.

1. The version 1 reader reconstructs process-derived groups. An agent still needed a smaller input language. [Actions](../../src/anakim_layout/actions.py) accept named choices only, refuse ambiguous exchanges of split occurrences and enforce corresponding trunk widths.
2. GDS readback checks the symmetry pairs it receives. A missing pair could escape a check limited to that list. The worker derives required pairs from the sized circuit or array slices and checks the full realized set, transforms and ports in addition to existing readback.
3. An SVG hit previously identified a polygon and reference index. The [media interface](media.md) links the hit to a group or routed net and can query the independent LVS database. Pixel queries require the stored camera and the same candidate bytes.
4. The generator CLI replaces its output index, and a reproduced schematic can itself be nonfunctional. [Sessions](worker.md) isolate sibling evidence, require functional schematic and extracted corners, reserve confirmation and compare the incumbent again after fresh replay.

## Release regression

All 139 representatives and all 7,710 release blocks passed the required physical checks, including negative controls on SKY130, GF180MCU, FreePDK45 and ASAP7. The [release replay checker](../../benchmarks/check_replay.py) matched the archived index, each GDS byte and every regenerated plan record. The five [mux pilot](pilot.md) layouts matched their individual hashes with standalone DRC and LVS. No replacement of `layouts/` was needed. See the [endpoint coverage](extremes.json) and [parameter sweep procedure](../parameters.md).

The specialized array tests changed masks intentionally. All 348 topology/process pairs passed GDS readback after an adjacent stage exchange, and reversing the edit restored each recipe. Wire decreased on 86, tied on 37 and increased on 225. The separate [32-case experiment](array.md) checked complete baseline, child and replay artifacts with standalone decks. It includes the 1,532-transistor flash array. The worker reproduced the selected GF180MCU stage swap, checked the new decision via and promoted the child on fresh verification.

## Paired search

The [historical reconstruction](electrical.md#reproduce-the-retrospective-comparison) found no measurement drift. The 100 test cases span 63 topologies. All topologies used as representatives on any process were excluded from this test. This retrospective experiment uses public outcomes. Unseen topology families and sizes remain for a prospective evaluation.

Each method starts from the same verified compact and same-ID short-wire layouts. This study requires functional schematic and post-layout TT, SS and FF, no explicit lumping, and at most 2% additional area over compact. It minimizes measured channel wire, then area. A failed check cannot remove a qualified incumbent. An unmet case retains its physical fallback.

| Method | Decisions before verification |
| --- | --- |
| Random | Shuffle the common action menu using the specified seed. |
| Local | Interleave edit types in deterministic order, starting with nearby changes. |
| Guided | Replay the [agent's choices](guide.json) made from the short-wire group names, longest signal runs, plate bindings and applicable edits. The stored zero-based indices resolve against a checked menu hash. |

All three use the same routed ranking for this geometric objective. Each receives eight trial routes, one physical and paired electrical attempt, one reserved confirmation and 1,800 seconds beyond common baselines. Duplicate recipes do not require a route. A repeated emitted GDS consumes a trial. An unusable shortlist can leave checks unspent. A candidate reaching confirmation runs the standalone physical and paired electrical checks in a fresh directory.

Seeds 19 and 73 give two random draws. Local search and the recorded guide are deterministic and are rerun independently. The repeats check reproducibility, and do not represent additional independent topologies or new agent calls. Guided choices were recorded once by Codex using structured data. This design measures the effect of those choices under fixed budgets. It cannot estimate generalization or the benefit of an online, adaptive model.

**All 600 runs retained every previously functional design.** All 575 attempted edits passed physical verification. Electrical checks passed for 505 of them. All 254 promotions survived fresh confirmation, with zero false acceptances. The complete paired set had no unsupported actions, timeouts or inconclusive checks. The unspent attempts had no eligible new layout on their shortlist.

| Method | Qualified designs per 100, each seed | Promotions, seeds 19 / 73 | Physical passes | Electrical passes | Duplicate proposals | Worker seconds per promotion |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Random | 89 | 18 / 16 | 179/179 | 157/179 | 127 | 299.8 |
| Local | 88 | 53 / 53 | 198/198 | 174/198 | 144 | 135.5 |
| Guided | 88 | 57 / 57 | 198/198 | 174/198 | 40 | 132.0 |

Guided search beat local search on 14 topologies, lost on four, tied on 44 and had mixed results on one. Across all 200 paired case and seed combinations this was 34 wins, 10 losses and 156 ties. The two deterministic methods selected identical GDS hashes across repeats for all 100 designs. Random search repeated its selection on 76.

The compact baseline passed 86 designs. Same-ID short-wire recovered two. Guided and local search further improved the verified geometric objective on 57 and 53 designs respectively, without recovering another electrical failure. Across 100 cases they saved 601.22 and 506.46 µm of channel wire respectively versus the best qualifying baseline or physical fallback. Random search recovered one more failure and left 11 unmet. The 12 still unmet by guided and local search are recorded explicitly.

The [per-run ledger](search.csv) includes qualification, signed worst margin, area, channel wire, duplicates, stop reason and elapsed seconds. Each selected GDS hash joins to its local candidate directory. The [summary](search.json) counts paired wins, losses and ties against local search. One topology votes once across processes and seeds. Conflicting non-tied outcomes are mixed. An unqualified result ties another unqualified result. The margin definitions and units are in the [cohort driver](../../benchmarks/agent_cohort.py). Margins from different families are not pooled.

One GF180MCU `split_source` worker lost its package import while the editable installation was being refreshed. That attempt was inconclusive and made no promotion. The original six paired runs took 283.9 worker seconds, including the interrupted check. All six were repeated under the same budgets. The ledger uses the complete replacement set.

Time measures worker search and verification, excluding common setup and offline inference. Concurrent jobs shared the host. The client supplied no billable token or currency counters, so those costs are unknown. No cost advantage is claimed. Deterministic local search remains the default.

### Reproduce the paired runs

Use the [electrical environment](electrical.md#worker-setup) and a fresh output root. Preparation saves one common baseline session per case. Run copies those validated inputs and evidence into independent experiments with identical budgets. Report rehashes the selected artifacts and original attempts and verifies each promotion against its fresh evidence.

```bash
mkdir -p build
out=$(mktemp -d build/search.XXXXXX)
export OPENBLAS_NUM_THREADS=1
.venv/bin/python benchmarks/agent_search.py prepare --out "$out" --jobs 6
.venv/bin/python benchmarks/agent_search.py run --out "$out" --jobs 6
.venv/bin/python benchmarks/agent_search.py report --out "$out"
```

Use `--topology git_pump_buffer` on all three commands for a smaller paired run. The 57-transistor pump has two long control nets, DB and IB5. Placing pairs adjacent in the N21 bank reduced channel wire by 2,400 nm on SKY130 and 3,960 nm on GF180MCU without an area change. Both children passed fresh verification. Independent integration of the 12–15 ns source and 27–30 ns sink windows matched all 96 pre/post current measurements for the two baselines and winners across processes, seeds and corners.

### Recovery with a longer route

Both random draws selected the same upper-row shift of +5 slots on GF180MCU `ag_sau_cfcc`. Compact and short-wire started with identical GDS. The shift added 2,640 nm of wire at unchanged area. It rescued both failing corners, TT and FF. In the 500–600 ns window at FF the output span fell from 67.68 to 31.32 mV, clearing the 66 mV maximum. On a fourfold finer timestep the corresponding spans were 67.93 and 31.24 mV. The [12 checked spans](recovery.csv) come from raw waveform extrema over the scoring window at standard and finer settings. Both local and guided search missed this move in their eight-trial budgets.

![FF output traces for the original and recovered GF180MCU amplifier in the 500 to 600 ns window](recovery.svg)

This case also illustrates how a starting point without electrical qualification is handled. A shorter route is unnecessary for the first candidate that meets all hard requirements. The session retains the original verified physical fallback.

## Electrical counterexample

On the 64-finger SKY130 power amplifier, doubling both PNET7 and PNET8 trunk widths from 560 to 1,120 nm moved the limiting SS tone closer to its 0.500 mV minimum. Widening alone still failed. All [nine paired measurements](pa.csv) came from the same release ID. Both wanted tones were checked from the 40–60 ns sine and cosine traces. Each layout passed standalone physical verification.

| Layout | Area (µm²) | Channel wire (nm) | Weakest SS tone (mV) | TT / SS / FF |
| --- | ---: | ---: | ---: | --- |
| Compact | 5,660.3065 | 978,850 | 0.45584 | pass / fail / pass |
| Matched trunk edit | 5,748.4169 | 1,014,690 | 0.49258 | pass / fail / pass |
| Characterized short-wire plan | 5,770.4445 | 978,560 | 0.50962 | pass / pass / pass |

Reproduce with the following start request. Propose `{"action":"widen_trunk","net":"PNET7","multiple":4}` on the compact ID and evaluate the child. The characterized plan includes additional edits. Its improvement cannot be attributed to a single change.

```json
{"op":"start","pdk":"sky130","topology":"ai_pa","design_id":"66c391274e666dd8e1a308a42ac0179e577ed86da66c5fe752d677e274724c19","limits":{"weakest_tone_v":{"min":0.0005}},"objective":[{"metric":"weakest_tone_v","goal":"max","tolerance":0.000001}]}
```

## Modality pilot

Five isolated agents of the same model received the same 11 questions, measurements and three verified mux candidates. One received only the structured data. Each of the other four saw the same aligned 2D crops, with either no supplement, sections and a projected stack, a waveform, or fixed-camera branch keyframes. No agent had access to the answer key. All five scored **11/11**. This easy case shows no measured accuracy gain. It cannot tell us whether the views help on harder layouts.

The [responses](modality-responses.json) and [scores](modalities.json) report each condition separately. The time field is an upper bound from dispatch through collection, including scheduling. Image bytes and rendering time are measured separately. There were no retries. Token and billing data were unavailable. Seed 1 labels the paired round, with no control over the model's internal sampling seed.

To reproduce, start the [electrical mux example](electrical.md#choose-conditions-and-limits), change CO's bottom plate to VSS on the short-wire parent and evaluate it. Pass that session as `$mux`. Pack generation requires the sweep extra and librsvg. Show each participant only its own prompt and adjacent PNGs. The scoring command below uses the archived answers.

```bash
study=$(mktemp -d build/modalities.XXXXXX)
.venv/bin/python benchmarks/agent_modalities.py prepare --session "$mux" --out "$study/pilot"
.venv/bin/python benchmarks/agent_modalities.py score --out "$study/pilot" --responses docs/agents/modality-responses.json
```
