# Verified layout sessions

The Python library and JSON Lines worker implement the [agent design](README.md) on all five processes. A client selects a release, inspects named objects, proposes edits and asks the worker to check them. The worker owns all paths, the release reader, the independent reference and the verification tools. Keep the session directory and the executable environment writable only by the operator.

Use the [interface guide](interfaces.md) to lock ports or groups, screen routing keepouts, inspect GDS connectivity and export a self-contained HTML review. Enable [local routing](local-routing.md) to repair blocked exits or inspect a stage with `region="1"`.

## Try a session

Follow the [repository setup](../../README.md#setup). Reinstall the editable package to get the `anakim-agent` command, or run the module directly with the existing Python environment. Sessions use SQLite and POSIX advisory locks.

```bash
set -e
mkdir -p build
run=$(mktemp -d build/session.XXXXXX)
.venv/bin/python -m anakim_layout.agents --session "$run" <<'JSON'
{"version":1,"op":"start","topology":"tg_mux","pdk":"sky130","views":[],"budget":{"trials":8,"physical":2}}
{"version":1,"op":"search","method":"local"}
{"version":1,"op":"inspect","history":true}
JSON
```

Each line returns one JSON object. Use `--request` with one JSON object to reopen the same directory for a single operation. The protocol defaults to version 1 and rejects unknown fields. Check each response's `status`, `qualified`, `best` and `remaining`. The stream stays open after a rejected request. Lengths are integer nm and areas are µm². Measurement names carry their electrical units.

The following example uses complete stage names from the action menu. On the released GF180MCU flash array the terminal swap saved 432,300 nm of channel wire at the original area. The [large-array checks](array.md) and [aligned views](media.md#locate-a-decision-output-in-a-128-stage-flash-array) show the independent verification and the changed via column.

```python
from pathlib import Path
from tempfile import mkdtemp
from anakim_layout.agents import Session

Path("build").mkdir(exist_ok=True)
worker = Session(Path(mkdtemp(prefix="flash.", dir="build")))
start = worker.request(dict(op="start", pdk="gf180mcu", topology="sys_flash_edge_128",
                            budget=dict(trials=3, physical=2, simulations=0)))
assert start["status"] == "pass", start
swaps = [a for a in start["actions"] if a["action"] == "swap_stages"]
guide = dict(view=start["attachments"][0]["id"],
             hypothesis="Exchange the terminal stages to shorten decision wiring.",
             actions=[swaps[-1], swaps[len(swaps)//2], swaps[0]])
result = worker.request(dict(op="search", method="guided", guide=guide))
assert result["status"] == "ok", result
print(result["confirmation"], result["metrics"], worker.root / result["gds"])
```

A request for `guided` search supplies actual decisions made by the caller. The worker never sends data to an inference service. The default search is deterministic. The [search comparison](evaluation.md) records the supplied choices, computational cost and limitations.

## Request reference

| Operation | Arguments and result |
| --- | --- |
| `start` | Required `topology` and `pdk`. Optional `design_id`, `constraints`, `objective`, `budget`, `electrical`, `limits`, `corners`, `views`. Builds the compact and same-ID short-wire baselines, with a single check if their GDS bytes coincide. Returns IDs, checks and an overview of the selected candidate. |
| `inspect` | Omit the target for session status and outstanding jobs. Use `history:true` for the journal, `job` for polling or `candidate` for a plan, graph, groups, interface, actions, evidence and [view options](media.md). Add `connectivity:true` for channel components and faults. Request `views:[]` for structured results alone. |
| `propose` | Required `parent` and `trials`. Optional `hypothesis`, stored `view` ID and `preview` count. Each action branches independently. The result includes exact routed dimensions, changed nets, deltas and constraint failures. Branch again from a child to compose moves. |
| `evaluate` | Required `candidate`. Choose `stage` from `physical`, `extraction`, `simulation`. Defaults to the session goal. Use `refine:true` for a finer paired transient. Physical checks run first and reusable evidence is rehashed. |
| `compare` | Required `parent` and `candidate`. Optional `viewport_nm`, `width_px`, `layers`, `images:false`, `branch:true`, `waveform`. Returns `movement` for ports, groups and outline even without images. Images show aligned masks, additions, removals and binding changes. Incomparable conditions suppress electrical deltas. |
| `promote` | Required `candidate` and `incumbent`, the best ID seen before the request, possibly null. A fresh replay must pass the required checks and strictly improve the declared order. The incumbent is checked again in the final transaction. |
| `run`, `cancel` | Each takes one `job` ID. Set `defer:true` on evaluate or promote to queue a job. A separate worker can call run while the client polls or cancels it. |
| `search` | Optional `method` (`local`, `random`, `guided`), `seed`, `parent`, `guide`, `trials`, `checks`, `simulations`, `promote`. Returns the trial ledger, separate Pareto sets, finalist, stopping reason and selected recipe and GDS when qualified. |

The agent can request up to 128 actions per proposal. Integer ranges are inclusive. For example, `{"action":"shift_upper","range":[-2,2]}` includes the unchanged parent. Keep object IDs from a particular candidate with that candidate's view ID. A pixel is a selection query only.

| Edit | Enforced scope |
| --- | --- |
| `swap_groups` with `groups:[a,b]` | Two intact groups on one row. Cannot silently exchange the identities of repeated split capacitors. |
| `shift_upper` with `slots` | Two occupied rows, −8 to +8 slots relative to the parent, preserving grid stagger. |
| `set_mim_bottom` with `group, net` | An actual terminal. All matched and split occurrences follow. |
| `widen_trunk` with `net, multiple` | Current or larger width up to four process units. Corresponding branch terminals move together. |
| `set_bank` with `group, arrangement` | A process-generated nested or adjacent bank with the same domains and required pairs. |
| `set_passive_variant` with `group, cell` | One generated cell choice, applied to equal-valued copies as a unit. |
| `set_port_side` with `net, side` | Existing port on the west or east boundary. A frozen port side cannot be overridden. |
| `swap_stages` with `stages:[a,b]` | Adjacent numbered array stages on both rows. |
| `route_local` | Reconnect displaced exits or route around blocked channel shapes on general floorplans. |
| `route_stage` with `stage, interface` | Use the complete action returned by `inspect` with `region`. Only private connections of that array stage can change. |
| `reinforce_supplies` | Add redundant cuts to eligible VDD and VSS landings on general floorplans. |

The last three actions require `constraints.local_routing=true`. The stage action is available through `propose` after inspecting that stage. A trial can fail when no path or supply landing fits. Every accepted change still requires whole-block verification.

## Requirements and budgets

The default objective minimizes channel wire, then area. The default area cap is 2% above the actual compact block. Set `constraints.max_area_growth` to zero to hold area. Additional hard constraints are `max_area_um2`, `max_width_nm`, `max_height_nm` and a `port_sides` mapping. Set `array_edits:false` to keep specialized planners inspection-only. The worker always preserves body domains, required matching, common-centroid patterns and terminals. `allow_lumped` defaults to false.

Use `fixed_ports`, `port_windows_nm`, `locked_groups`, `lock_baseline` and `routing_keepouts` to [preserve an interface](interfaces.md#choose-an-interface). These constraints are optional.

Each term in the ordered `objective` array accepts a `metric`, `goal` of `min` or `max`, nonnegative tie `tolerance` and optional stopping `target`. Physical metrics are `area_um2`, `width_nm`, `height_nm` and `routing_length_nm`. For electrical objectives, the worst requested corner governs each metric. The [electrical guide](electrical.md) covers model setup, per-corner `limits`, margin signs, timesteps, raw traces and extraction coverage. SKY130, GF180MCU and MOS-only ICsprout55 blocks support electrical testing. Unsupported or missing evidence leaves the requirement unmet.

Default budgets beyond common baselines are 128 `trials`, 8 `physical` checks, 3 `simulations` including extraction requests, 1 reserved fresh `confirmations` run and 32 `media` attachments. `seconds` defaults to 3,600 elapsed seconds including idle time. A failed or cancelled job consumes its reservation. Cached images do not spend another media unit. Baseline previews, in-process routing and image rendering are synchronous. The worker checks the deadline before reservations and terminates overdue verification process groups. Expired sessions retain their files and journal.

Search starts from the chosen lock baseline, normally the short-wire ID, unless a parent is supplied. It interleaves local action types, shuffles a seeded random menu or tries the caller's ranked actions first. A guide requires `actions` and `hypothesis`, and can link a `view`. For geometric objectives the same routed proxy ranks each method's shortlist. For an electrical objective, explicit guided preferences take priority and a second action type is sampled when available. No estimated improvement changes the selected layout. Use `promote:false` to inspect finalists before spending the confirmation.

## Evidence, interruption and recovery

The session includes a hashed `manifest.json`, a transactional `journal.sqlite3`, immutable previews under `candidates/<GDS SHA-256>/`, job-specific check directories and a separate media cache. Jobs store their evidence paths relative to the session. Use a fresh directory for another sizing or a different implementation of the generator, decks, verification or scoring code. Negative controls are shared across sibling sessions under a worker-owned directory keyed by the process and checking environment. The session directory is a trusted local workspace. Do not expose filesystem or shell access to an untrusted client.

`rejected` identifies invalid requests, `unchanged` identifies duplicate recipes or GDS, and `routed` identifies an unverified edit. A measured violation is `failed`. Missing evidence or a tool error is `inconclusive`. The `physical`, `violations` and `simulation` fields remain distinct. `best` is null if no candidate qualifies. `fallback` may still name a physically verified layout. Block checks have the project's [documented physical scope](../scope.md).

Reopen the directory and inspect the job list. Queued jobs keep their reservations. A second run on a live job observes the existing owner. If that owner died, running the job again marks the abandoned attempt inconclusive. Submit a new evaluation to retry within budget. A confirmation always uses a new directory and cannot overwrite a later incumbent. The original plans and logs remain accessible after promotion.

For a legacy result the trusted Python caller can pass `legacy=Path("…/result.json")` to `Session.start` with the original release ID. The worker regenerates both baselines. A matching GDS hash enables the reconstructed recipe. Otherwise only the regenerated candidates are editable, and `inspect` with `candidate="legacy"` returns read-only masks.
