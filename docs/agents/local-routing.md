# Route around a blocked channel

**Use `route_local` when a straight route conflicts with an integrated pin or a reserved area.** The worker keeps the placed rows and unaffected nets in place. All ten constrained bandgap cases passed block checks, replay and paired simulation at three corners. The detours cost between 0.150 and 1.260 µm of wire. Leave the default router on for unconstrained designs.

[Measured data](layout-tools.csv) · [Benchmark](../../benchmarks/layout_tools.py) · [Pin locks and fault tracing](interfaces.md) · [Worker protocol](worker.md)

## Try a blocked exit

After [setup](../../README.md#setup), run this example from the repository root. It reserves two rectangles on metal 3 (M3). The original route passes physical checks but crosses the reserved areas, so it is available as a fallback while `best` is empty.

```bash
mkdir -p build
run=$(mktemp -d build/detour.XXXXXX)
.venv/bin/python - "$run/worker" <<'PY'
import sys
from anakim_layout.agents import Session

worker = Session(sys.argv[1])
obstacles = [[0, 36970, 3375, 37120], [3175, 36240, 4745, 36390]]
start = worker.request(dict(
    op="start", topology="emitter_ballast", pdk="sky130", views=[],
    design_id="004cf04adea6ce5ff3f0fec49d8a618446eb59c12dbe7a85ffc1340fccc3f400",
    constraints=dict(local_routing=True, max_area_growth=0,
                     fixed_ports=["OUT", "E1", "E8", "SUM", "VDD", "VSS"],
                     routing_keepouts=[dict(layer="met3", rect_nm=r) for r in obstacles])))
parent = start["fallback"]
assert parent and start["best"] is None, start
trial, = worker.propose(parent, [dict(action="route_local")])["trials"]
assert trial["status"] == "routed" and not trial["violations"], trial
child = trial["candidate"]
info = worker.inspect(child, net="OUT", connectivity=True, views=[])
print(info["net"]["methods"], info["net"]["paths_nm"], trial["delta"])
assert not info["connectivity"]["issues"]
assert worker.evaluate(child)["qualified"]
assert worker.promote(child, start["best"])["promoted"]
PY
```

This example asks for physical qualification. Add `electrical=True` to the start request with the [simulation environment](electrical.md) to require schematic and extracted function at TT, SS and FF. The benchmark below runs these electrical checks separately. The worker reruns the checks requested in the session before promotion.

Keepouts and [pin windows](interfaces.md#choose-an-interface) use integer nanometres from the lower-left corner of the block. A keepout forbids positive-area overlap on its specified top-cell layer. Include any additional clearance in the rectangle. You can also request the repair on a routed trial that displaced a locked pin. The worker derives the coordinates from the verified baseline and returns the pin to its original exit column. For a window, it chooses the allowed height closest to the baseline height. A new side or incompatible width can still make the lock impossible.

## What changes

The worker enables the new actions only with `constraints.local_routing=true`. The client cannot submit paths, cut positions or polygons.

1. Pick the nets whose metal, cuts or pins conflict. Reserve unchanged interconnect, device leads and endpoints. An M2 trunk joins fixed exits and M3 risers. A blocked trunk cut can move up to four pitches along its own trunk. The cut at the device stays put.
2. Try straight, L and Z connections on the original layer. If these fail, A* searches along the expanded obstacle edges. It scores path length and adds a pitch per turn. The window extends at most eight pitches beyond each end and stays in the channel. Search stops at 512 combined x and y coordinates, 2,048 queue removals or 12 bends per connection. A repair allows at most 128 keepouts, 16 affected nets and 128 risers. A failed net goes first on the next attempt, up to three distinct orders.
3. Check the emitted rectangles, cut sizes, via enclosure, wire spacing, unchanged device landings, pin locations and keepouts. Whole-block DRC and LVS decide physical acceptance. A failed search leaves the parent intact. Read the rejected trial's error or the routed trial's `violations`.

The [version 2 plan](replay.md#plan-version-2) preserves the fixed inputs and the realized paths. Search and replay use the same deterministic algorithm. Wire length sums the centerline runs and both trunk end allowances. Landing pads and cut area do not add length.

## Limit a repair to one stage

For the released `sys_flash_edge_128`, enable local routing and use a single M3 keepout at `[1240, 16840, 1440, 17040]` on SKY130. Inspect the fallback with `region="1"` and `views=[]`. The response contains the two group IDs, 23 boundary pins, four private nets and nearby blocked shapes. Region geometry is in **GDS coordinates**. Use `interface.outline.origin_nm` to translate to the block frame.

```python
region = worker.inspect(parent, region="1", views=[])["region"]
print(region["boundary_pins"], region["blocked"], region["private_nets"])
trial, = worker.propose(parent, [region["action"]])["trials"]
```

Use the action returned by the worker. It binds the stage to the parent recipe and constraints. The action was rejected after exchanging stages 1 and 2. A repair can change only nets entirely inside the selected stage. Shared wiring and public pins are obstacles. Inspect the new parent again after any placement change.

On both processes the edit changed only `HIGH1`. The entire array of 1,532 MOS devices, 128 resistors and 385 ports passed DRC, LVS and replay. The outline stayed fixed. Wire grew by 460 nm on SKY130 and 580 nm on GF180MCU. A fresh worker confirmation reproduced the SKY130 edit.

The [12 paired flash simulations](flash-regions.csv) retained function. Magic extracted distributed resistance on all 1,023 circuit nets. The benchmark measures the output at three DC inputs. It uses the repository's exact DC reduction of the extracted network, where capacitances are open circuits. The original and edited output voltages agreed to the precision of the saved tables. This check cannot measure settling time.

| Process | Extracted resistors / capacitors | TT gain | SS gain | FF gain |
| --- | ---: | ---: | ---: | ---: |
| SKY130 | 131,157 / 134,807 | 0.997385 | 0.997396 | 0.997392 |
| GF180MCU | 111,971 / 124,395 | 0.994202 | 0.992784 | 0.995108 |

Ordinary ngspice sweeps hit the 600 s timeout. The [flash driver](../../benchmarks/flash_regions.py) solves each bias separately with schematic voltages as initial guesses on the corresponding extracted nodes. These guesses are released during iteration. All three output samples and supply currents were checked against the raw traces. The one ordinary sweep that completed, GF180MCU TT on the straight layout, agreed in gain within 6 × 10⁻¹².

## Fixed-size measurements

The following rows compare the same released `emitter_ballast` sizing within each process. Each row is an independent run. The first case requests an OUT exit 150 nm lower. The other cases keep all six pin locations. The table shows added channel wire in nm relative to the 152,615 nm SKY130 and 182,165 nm GF180MCU straight routes.

| Constraint | SKY130 | GF180MCU |
| --- | ---: | ---: |
| New fixed OUT height | 150 | 150 |
| M2 obstacle | 380 | 420 |
| M3 obstacle | 460 | 580 |
| Blocked via2 | 400 | 660 |
| Two M3 obstacles requiring A* | 920 | 1,260 |

All ten changes retained the original area. Across the thirty extracted corner comparisons, the largest absolute change in reference voltage from the straight layout was 0.124 µV or less. This test measures the cost of meeting a physical constraint. It gives no evidence of improved reference accuracy.

### Redundant supply vias

Use `{"action":"reinforce_supplies"}` in a separate trial with local routing enabled. The router tries one extra cut beside each existing VDD or VSS transition in the open channel. It extends the M3 landing horizontally over the existing wide M2 trunk. It checks the full pad, the two metal enclosures, nearby cuts and reserved areas. Restricting additions to the open channel excludes device rows and capacitor plates. A tapped supply outside the channel can have no eligible sites.

| Process | Extra VDD and VSS cuts | Mean VDD to PMOS resistance (Ω) | VDD capacitance (fF) |
| --- | ---: | ---: | ---: |
| SKY130 | 12 | 150.725 → 148.414 | 19.829 → 19.919 |
| GF180MCU | 10 | 23.326 → 21.003 | 28.931 → 29.140 |

The resistance is the mean effective path from VDD to its three PMOS diffusion terminals. For each terminal the solver grounds VDD, injects one ampere and leaves other terminals open. The load includes substrate and incident coupling with other nets held fixed. This experiment does not establish reliability or current capacity.

### Two rows of matched inputs

The [four-finger grid](../align/centroid.md#released-process-dimensions) uses 500 nm gates with input widths of 3,000 nm on SKY130 and 3,400 nm on GF180MCU. The benchmark uses a bias of 0.55 times the supply. These are grid cases without released design IDs. The experimental `plans.alternating_recipe` uses isolated one-finger units with independent access columns. Each half has two rows, AB over BA, reflected across the pair axis. KLayout traced four gates from each input and measured the order from bottom to top. IP and IM had coincident centers in both variants. The separate `source_degenerated` control preserved distinct S1 and S2 nets. The five-transistor pair kept its shared SRC.

| Five-transistor OTA | Area (µm²) | Mean input C (fF) | Mean gate path R (Ω) | Extracted TT transconductance (µS) |
| --- | ---: | ---: | ---: | ---: |
| SKY130 AABBBBAA | 188.352 | 5.786 | 297.904 | 113.404 |
| SKY130 ABBA / BAAB | 437.432 | 12.908 | 371.677 | 113.327 |
| GF180MCU AABBBBAA | 360.730 | 6.597 | 61.616 | 167.244 |
| GF180MCU ABBA / BAAB | 948.860 | 17.556 | 60.636 | 166.991 |

The extra access columns more than doubled both input loading and area in these two cases. Keep the single row as the default. The data do not measure random mismatch or yield.

## Check the defaults

All **7,760 archived layouts** reproduced their original GDS bytes and version 1 plans. The newer Anakim checkout at `46273db` has 7,835 supported layouts. All passed GDS readback, DRC and LVS. All 181 standalone representatives matched the corresponding sweep hashes. Both sweeps caught the deliberate faults on all five processes.

| Process | Current layouts | Added since the [fixed release](../release/README.md) | Existing topologies with a different selected design ID |
| --- | ---: | ---: | ---: |
| SKY130 | 7,080 | 2 | 0 |
| GF180MCU | 205 | 2 | 1 |
| FreePDK45 | 214 | 2 | 0 |
| ASAP7 | 223 | 2 | 1 |
| ICsprout55 | 113 | 67 | 14 |

The source checkout changed during the run. We checked 7,792 layouts on the original inventory, then reran all 113 ICsprout55 layouts and its 42 representatives with the new training sizes. We matched the combined inventory against the new checkout and replayed all 7,835 plans there. Every unchanged design ID retained its original GDS hash. The [release archive](../release/index.csv) stays at the fixed sizes.

## Reproduce

Use the [Magic and ngspice setup](electrical.md#sky130-and-gf180mcu) with the optional simulation and sweep dependencies. Run from the repository root.

```bash
uv pip install -e '.[test,simulation,sweep]'
mkdir -p build
run=$(mktemp -d build/tools.XXXXXX)
export OPENBLAS_NUM_THREADS=1
.venv/bin/python -m benchmarks.layout_tools --out "$run/results" --jobs 4
.venv/bin/python -m benchmarks.flash_regions --library "$run/results" --out "$run/dc" --jobs 4
```

The driver verifies each design and replays its plan into a fresh directory. It checks the original hashes of the bandgap and flash baselines. The [CSV](layout-tools.csv) includes the individual IP and IM loads and resistances, GDS hashes, design IDs where available, corner measurements and extraction counts. All 26 layouts passed physical checks and reproduced their GDS and plan bytes. The 22 bandgap and OTA layouts passed 66 paired simulations with no explicitly lumped nets. Magic counts additional internal nodes in folded passives. All nine circuit nets in the bandgap have distributed wire resistance.

The run used KLayout 0.29.12, Magic 8.3.720 and ngspice 36. Magic rescaled the input grid and reported zero extraction feedback. ngspice used the time-zero supply value for the transient bandgap fixture. The reference voltage was averaged over 800–1,000 ns. The OTA results use the saved DC, AC, supply and pulse tables.
