# Inspect layout edits and compare traces

`inspect` and `compare` return inline SVG images under `attachments`. Each item's `data` contains the complete SVG, with its metadata embedded in the image. Display the SVG alongside the numeric response. If a client cannot display SVG, render it at its declared pixel dimensions or use the structured hits and measurements directly.

## Check the mux crossing

The following Python example uses the same JSON objects as the agent CLI. Run it from the repository root with the [usual setup](../../README.md#setup). It creates a fresh physical session, identifies the CO group using the circuit graph, then changes its bottom plate. The example chooses the existing action from the short-wire parent's menu.

```python
from pathlib import Path
from tempfile import mkdtemp
from anakim_layout.agents import Session

Path("build").mkdir(exist_ok=True)
root = Path(mkdtemp(dir="build", prefix="agent-media."))
worker = Session(root)

def ask(op, **options):
    reply = worker.request(dict(version=1, op=op, **options))
    if reply["status"] not in {"ok", "pass", "routed"}:
        raise RuntimeError(reply)
    return reply

start = ask("start", topology="tg_mux", pdk="sky130", views=[],
            design_id="000698e3c1dc3ba2e4ad5fde8c2f60623228dc79c11e1d432e6146819e177986")
parent = start["baselines"]["short"]
camera = dict(viewport_nm=[29700, -820, 32700, 1280], width_px=600,
              layers=["met2", "via2", "met3"])
old = ask("inspect", candidate=parent, point_nm=[30800, 305],
          views=["crop", "section_x", "stack_3d"], **camera)
crop = old["attachments"][0]
clicked = ask("inspect", candidate=parent, view=crop["id"], pixel=[220, 195], views=[])
assert clicked["hits"] == old["hits"]
assert {hit["layer"] for hit in clicked["hits"]} == {"met2", "via2", "met3"}

co, = old["graph"]["groups"]["CO"]
edit, = [a for a in old["actions"] if a == dict(action="set_mim_bottom", group=co, net="VSS")]
proposal = ask("propose", parent=parent, trials=[edit], view=crop["id"],
               hypothesis="Move the CO bottom plate to VSS to reduce the load on OUT")
child = proposal["trials"][0]["candidate"]
ask("evaluate", candidate=child)
new = ask("inspect", candidate=child, point_nm=[30800, 305], views=[], **camera)
assert {hit["layer"]: hit["net"] for hit in new["hits"]} == {"met2": "OUT", "met3": "VSS"}
pair = ask("compare", parent=parent, candidate=child, branch=True, **camera)
assert pair["changed_bindings"]["mim_bottom"]["CO"] == ["OUT", "VSS"]
for i, item in enumerate(pair["attachments"]):
    (root / f'{i}-{item["kind"]}.svg').write_text(item["data"])
print(root, pair["layer_changes"]["via2"])
```

The child has no VIA2 at the queried crossing. At `[30800, 890]` nm the child has a cut joining the riser to VSS. The aligned comparison reports 45,000 nm² of VIA2 added and the same area removed, accounting for both CO columns. Physical verification does not measure the effect on mux error. The [pilot](pilot.md) explains the electrical experiment.

## Views and selection

| Request | Returned evidence |
| --- | --- |
| `views=["overview"]` | Top-down GDS with group outlines, ports and paired symmetry axes. `groups` includes bounds, members and pair patterns. |
| `views=["crop"]` | The selected layers in a fixed viewport. Pass `group` or `net` for an automatic crop and highlight. |
| `point_nm=[x,y]` | All touching masks, including boundaries, with vertices in integer nm. A point alone zooms to the local neighborhood. |
| `view=id, pixel=[x,y]` | Exact readback at the stored camera coordinate. Only top-down crops, overviews and marker images support this inverse transform. |
| `view=id, pixel=[left,top,right,bottom]` | Shapes intersecting the selected pixel rectangle with positive area. The returned crop rounds outward to integer nm. |
| `views=["section_x"]` or `["section_y"]` | A vertical section at the supplied point's fixed x or y coordinate. Each object's intervals use the other coordinate in nm. |
| `views=["stack_3d"]` | A fixed parallel projection of clipped GDS masks. The camera, lower-to-upper layer order and object map accompany the SVG. |
| `marker=0` | A crop of the first recorded DRC marker. Orange shading indicates bounding-box proximity within one slot. `nearby` lists up to 16 objects and their bounding-box gaps to the marker. Use the rule report for the actual violation. |
| `views=[]` | Structured evidence without image attachments. |

The 2D viewport is `[left,bottom,right,top]` in top-cell nm. Pixel coordinates start at the upper-left edge, with y increasing downwards. Multiply `pixel_to_nm` by `[x,y,1]` to recover the layout position. Keep the original view ID when querying a pixel. A different candidate, altered metadata or a point outside the camera invalidates the selection. An edit requires an object ID from the action menu.

For arrays with over 100 references, the overview uses top-cell masks with annotated device bounds. Its `scope` is `top_cell_polygons`. A pixel query reads the underlying device masks locally. Use a group crop to inspect a stage in a wide array such as `flash_preamp_6b`. A rectangular selection from this schematic overview can include up to 100 references.

Sections and stacks use schematic vertical spacing. Their default layers are `met2`, `via2` and `met3`. Layer names follow [Anakim's technology definitions](../../src/anakim_layout/tech.py). Image overlap alone is insufficient to establish connectivity.

## Measure a matched pair or a loaded net

With a `group` ID, `pairs` reports the measured GDS gate centers and centroids in nm. The placement recipe identifies which strips belong to each transistor. On a common-centroid crop showing diffusion and poly, two colors in `gate_colors` identify the alternating ABBA strips. `channel_xor_nm2` measures the symmetric difference between top-level route masks in the left half of `window_nm` and the reflected right half. It includes other nets inside that window, so a difference can identify an asymmetric neighbor even when the two device cells are perfectly mirrored.

With a `net` name, `wire_nm`, via counts and parallel overlaps come from the routed plan. A checked extraction adds its RC graph hash, mapped probe, segment count, explicit lumping status and measured coupling to named neighbors in fF. Nets without a mapped endpoint cannot contribute to the named breakdown. The [electrical guide](electrical.md) explains total parasitic load and simulation scope.

## Locate a decision output in a 128-stage flash array

In the GF180MCU [stage-swap experiment](array.md), exchanging stages 127 and 0 moved the lower riser of `XDECISION127_X` from x = 3,496,020 to x = 3,515,820 nm. The trunk stayed at y = 43,090 nm. Both layouts have 1,532 transistors and 128 passives. The [two-frame animation](flash-branch.svg) holds the camera still across the swap.

At the new via center the parent's GDS has only met2. The child has met2, via2 and met3. Probing each of those masks in the child's LVS database returns `XDECISION127_X`. The red dashed line marks that point in the section.

![Section through the new decision riser showing its via landing on the rightmost met2 trunk](flash-section.svg)

![Exploded GF180MCU stack showing the two visible cuts among nearby decision risers and parallel trunks](flash-stack.svg)

Use these camera settings with the child from the array experiment to reproduce both views.

```json
{"op":"inspect","candidate":"8234acd18fbcf010c9bdbe6a44b22a674a55ecc85ab1bebca49baeff81a57815",
 "point_nm":[3515820,43090],"net":"XDECISION127_X",
 "viewport_nm":[3510540,40050,3521100,46130],"width_px":650,
 "layers":["met2","via2","met3"],"views":["section_x","stack_3d"]}
```

## Evidence and comparison

Channel hits carry the net assigned by matching the exact GDS shape to the saved route. Device hits carry a reference index, member name and group ID. With the optional Python KLayout package from `.[sweep]`, point queries on verified blocks also probe the saved LVS database on available metal and via layers. `extracted_net` and `lvs_sha256` identify this independent evidence. Unnamed extracted nets can have tool-generated names. The per-net `parallel` list measures projected trunk overlap and edge separation. Extracted capacitance appears separately when available.

By default `compare` supplies two aligned images and a mask delta. Green denotes additions, red removals and purple channel segments that changed net on common geometry. Layer areas in nm² refer to the chosen viewport and layers. A full comparison involving large arrays uses channel masks and annotated bounds. Specify a viewport to include device masks. `branch=true` adds an animated SVG with one second per edit and a frame index holding each candidate, action, scores and keyframe hash. These are optimization steps. Clients without SVG animation can decode each embedded image's base64 `href`.

For a session started with `electrical=true`, request an extracted transient comparison after both candidates have completed paired simulations under matching conditions.

```python
plot = ask("compare", parent=parent, candidate=child, images=False,
           waveform=dict(corner="SS", probe="OUT", window_ns=[11, 12]))
print(plot["waveform"])
```

The upper plot shows the traces on a shared scale. The lower plot gives candidate minus parent. The window mean uses all samples on the union of both time grids with linear interpolation at the endpoints. Each trace records its file, SHA-256, probe column, solver step and applicable scoring windows. The mux pilot gives a mean voltage change of approximately +42.11 µV over this interval. Set `refine=true` inside `waveform` to select paired refined runs. DC-only sweeps have no time waveform.
