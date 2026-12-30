# Replay a routed plan and inspect its GDS

Each block built with `anakim-layout` now has a `plan.json` beside its GDS and `result.json`. Use the plan to regenerate the exact layout, including a short-wire or characterized result. Use the GDS itself for mask views. Use the [agent worker](worker.md) for bounded editing, evaluation and promotion.

## Reproduce a block

Run from the repository root after [setup](../../README.md#setup). These commands select the [mux pilot](pilot.md) design, then rebuild it from its plan into a fresh directory.

```bash
set -e
mkdir -p build
run=$(mktemp -d build/replay.XXXXXX)
id=000698e3c1dc3ba2e4ad5fde8c2f60623228dc79c11e1d432e6146819e177986
.venv/bin/anakim-layout --pdk sky130 --topology tg_mux --design-id "$id" --short-wires --out "$run/short"
block=sky130/mux/tg_mux
.venv/bin/anakim-layout --replay "$run/short/$block/plan.json" --out "$run/replay"
cmp "$run/short/$block/tg_mux.gds" "$run/replay/$block/tg_mux.gds"
```

The replay command takes the sizing, process, matching and refinement settings from the plan. It resolves the design against the local release, reconstructs the groups from the sized circuit and process data, joins the rows and routes once. It compares the resolved channel, pin locations and GDS SHA-256 before verification. Unknown versions, changed inputs, missing groups and inconsistent records fail the run. The output directory must be new or empty.

Check the exit status, `summary.json`, `index.csv` and the block's `result.json`. The result gives the plan filename and its SHA-256. A plan is written after readback, so it can also accompany a failing DRC or LVS result. Each replay runs readback, DRC and LVS again. Like other single-topology builds it skips negative controls. The representative and full sweeps run the controls. [Physical scope](../scope.md) applies. Electrical checks use the separate [post-layout flow](../postlayout/README.md#run-the-checks).

## Compare masks in one coordinate system

In the same shell, render the channel over CO. The viewport is `[left, bottom, right, top]` in integer nm in the GDS top cell. Reuse it and the pixel width for every candidate. Omitting the viewport fits a single block overview to its own bounds.

```bash
.venv/bin/python -m anakim_layout.views "$run/replay/$block/tg_mux.gds" \
  --pdk sky130 --candidate short --layers met2 via2 met3 \
  --viewport-nm 29700 -820 32700 1280 --width-px 600 \
  --point-nm 30800 305 --point-nm 30800 890 --out "$run/co"
```

The command writes `view.svg` and `view.json` and prints the JSON. Send the SVG with its metadata to an image client. The view ID incorporates the candidate, GDS hash, renderer version, layer legend and camera. The SVG embeds the same metadata. The JSON adds the point queries. Mask colors remain fixed across views and cuts are drawn last.

The transform maps continuous pixel coordinates from the upper-left edge. Multiply the two rows of `pixel_to_nm` by `[x, y, 1]`. Here each pixel spans 5 nm. Pixel `(220, 195)` maps to `(30800, 305)` nm. The short-wire GDS has M2, M3 and VIA2 there. In the plate variant the cut moves to `(30800, 890)` nm. A point query returns all touching polygons, including boundaries. Overlap alone cannot establish electrical connectivity.

```python
from anakim_layout import views
from anakim_layout.tech import SKY130

view = views.render(gds, SKY130, candidate="short", width_px=600,
                    viewport_nm=[29700, -820, 32700, 1280], layers=["met2", "via2", "met3"])
assert view.at_pixel(220, 195) == view.at_nm(30800, 305)
assert {hit["layer"] for hit in view.at_pixel(220, 195)} == {"met2", "via2", "met3"}
```

Here `gds` is the path to the short-wire file. The returned shape IDs correspond to SVG polygon IDs within that GDS. A non-null `instance_index` indexes `result.json`'s `instances` array in top-cell reference order, including reflected instances. A null index denotes a top-cell polygon. Check the GDS hash before joining data across files.

## Plan version 1

| Field | Contents |
| --- | --- |
| `inputs` | Phase, design ID, topology, category, PDK, complete sizes and bias values, ports, excluded elements, source and graph hashes, process hash, model revision, gdstk version and placement flags |
| `placement` | Ordered lower and upper groups, bank domains, members, selected cells, pairs, split occurrences, MIM bottom nets, staggered upper offset in nm, array mode and trunk multipliers |
| `routing` | Channel height and length in nm, track count, port positions, trunks and riser pins |
| `gds_sha256` | Exact emitted bytes identified by SHA-256 |

Group IDs include the topology, body domain, hierarchical member names and occurrence. Repeated splits of one capacitor share a binding. Trunks use `[left, right, y, width]` in nm. Pins use `[row, x, local_y, landing_via]`. The landing y coordinate is `local_y` on row 0 and `height_nm - local_y` on row 1. Each riser also has a VIA2 at its trunk.

For Python callers, `placement.select_plan` returns the winning groups, resolved rows and channel. `layout.emit_gds` writes that selection directly. `plans.recipe` returns a detached description and `plans.realize` rebuilds and routes it. The [five-candidate pilot](pilot.md#reproduce-in-a-fresh-directory) shows how trusted Python experiments can pass a recipe through `build.build`. Array plans must match a complete generated arrangement with any [whole-stage permutation](array.md) reapplied. Edited recipes can also record fixed port sides. Both optional fields are omitted for the original plans. A legacy GDS remains viewable without a plan.

## Plan version 2

Only [local routing and alternating rows](local-routing.md) use version 2. Ordinary plans still use version 1. The worker protocol stays at version 1.

`placement.route_options` records the requested block-relative keepouts and exits, the array stage or the supply cut option. `placement.alternating` selects the experimental two-row cells. Replay rebuilds the original straight channel first. It computes the replacement paths again and rejects any mismatch with the saved routing, GDS hash or version.

For each affected net, `routing.detail` contains its complete M2 and M3 paths, absolute cut centers, optional M3 landing pads, the routing methods and wire length. All coordinates there are integer GDS nanometres. For these nets the straight `trunks_nm` and `pins_nm` describe the underlying track assignment. Use `paths_nm` and `cuts_nm` for the final metal and contacts. Unaffected nets retain their version 1 interpretation.

## Check the release

The check below compares the new index to the [archived representatives](../release/index.csv), replays all 181 plans and repeats GDS readback. It requires identical GDS bytes and plan hashes. Use `--all` on both commands for all 7,760 blocks. The release used `--batch-size 64` on the full build.

```bash
.venv/bin/anakim-layout --jobs 6 --out "$run/reps"
.venv/bin/python benchmarks/check_replay.py --library "$run/reps" --out "$run/check"
.venv/bin/python -m pytest -q tests/test_plans.py tests/test_views.py
```
