# Whole-stage edits on large arrays

To keep every stage in place and reroute a private connection, use the [stage routing guide](local-routing.md#limit-a-repair-to-one-stage). The whole-stage operations below change placement.

The array planner assigns each numbered stage its transistor banks, matched pairs and local passives before balancing the rows. A `swap_stages` action exchanges two adjacent entries in the current stage order. Each stage keeps its original row assignments and internal order on both rows. Unnumbered groups such as a shared decoder keep their position in the sequence. The engine rejoins the groups, reapplies well spacing and reroutes. Replay checks both rows against a complete process-derived array option and the recorded permutation.

Use the stage names in the candidate menu. For example, the last two stages in the released `sys_flash_edge_128` floorplan are `"127"` and `"0"`. The order comes from the block hierarchy. Numeric sorting would select a different pair.

```json
{"action":"swap_stages","stages":["127","0"]}
```

A `set_port_side` action also supports these arrays. Its `net` must be an existing port and its `side` must be `"west"` or `"east"`. General row shifts, individual bank edits, plate changes and trunk overrides remain unavailable on arrays. The version 1 plan records `stage_order` and `port_sides` only when present.

## Measured results

The [physical benchmark](array.csv) verified 32 baselines, 32 edited layouts and 32 fresh replays with KLayout 0.29.12. All passed readback, DRC and LVS. The shortest of three sampled edits reduced channel wire within the original area in 12 cases, tied on wire in four and increased wire in 16. A strict wire objective would retain the baseline in the latter 20 cases.

The largest circuit by transistor count was `sys_flash_edge_128`, with 1,532 MOS devices, 128 passives and 385 ports. Each selected edit preserved the exact baseline area.

| Process | Stages exchanged | Baseline wire (nm) | Change (nm) |
| --- | --- | ---: | ---: |
| SKY130 | 127 and 0 | 480,682,665 | −13,070 |
| GF180MCU | 127 and 0 | 657,427,560 | −432,300 |
| FreePDK45 | 127 and 0 | 257,892,930 | +390 |
| ASAP7 | 1 and 2 | 71,040,474 | +1,566 |

## Reproduce the physical benchmark

Run from the repository root in a fresh directory with the [standard setup](../../README.md#setup).

```bash
mkdir -p build
run=$(mktemp -d build/array-actions.XXXXXX)
.venv/bin/python benchmarks/array_actions.py --jobs 4 --out "$run"
cmp "$run/array.csv" docs/agents/array.csv
```

The [benchmark](../../benchmarks/array_actions.py) selects one large circuit from each of eight array families and uses the [archived release](../release/index.csv) design ID for each process. Each baseline must match the released GDS hash exactly. The benchmark routes three independent adjacent swaps from that baseline at the first, middle and last positions in the menu. The shortest of those three goes through standalone checks even when the baseline is shorter. A tie selects the earliest trial.

The output contains `baseline`, `child` and `confirmation` directories. Each block receives GDS readback, matching and port checks, DRC and LVS. Confirmation also requires byte-identical replay of the child. The summary records negative controls and deck hashes. The [CSV](array.csv) reports child minus baseline. Its three trial deltas are routed estimates. The selected child's area comes from the emitted GDS. `shorter_within_area` requires strictly shorter channel wire and no area increase.

These are individual block checks within the [physical scope](../scope.md). They measure a deterministic sample of stage swaps. They do not test electrical behavior or establish any advantage for a language model.
