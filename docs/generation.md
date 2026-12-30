# Choose a layout build

Use [the bandgap tutorial](../README.md#generate-and-verify) for one reproducible layout. Omit the design ID to let the generator select a size, or expand the run to a class, a process or the whole release. Every run replaces the output directory's index and summary.

## Select a sizing and placement

The generator reads the phase tables, matches the circuit graph to `dut.sp` and ranks released sizes. It prefers more functional schematic corners, sizes suitable for metal-insulator-metal (MIM) capacitors where available and smaller converter arrays. The design ID breaks ties. The `functional_corners` column describes the schematic.

| Option | Effect |
| --- | --- |
| Default | Search one or two facing rows. Minimize the routed bounding box, breaking ties by channel wire length. |
| `--short-wires` | Try bank order and capacitor plate connections within 2% of the compact area estimate. |
| `--refine-wires` | Start from short wires and try additional bank, group, plate, offset and port choices without further area growth. Check [pin movement](agents/interfaces.md). |
| `--mirror-only` | Keep each input device in a single strip for a [matching comparison](align/centroid.md). |
| `--optimized` | Use [characterized selections](../src/anakim_layout/config/optimized.json) where available. This can change the design ID. |
| `--replay FILE` | Recover the exact sizing, groups and wiring from a [saved plan](agents/replay.md) and rerun physical checks. |

The generator keeps matched pairs on the same row with mirrored terminal access. Equal complementary differential inputs with even counts of at least four fingers use a common centroid by default. Separate sources keep their own diffusion. The search also considers resistor folds, capacitor shapes, well spacing and row alignment. Specialized [arrays](agents/array.md) and [characterized floorplans](../src/anakim_layout/config/floorplans.json) keep their own placement strategies.

## Run a sweep

After [setup](../README.md#setup), choose the command for the coverage you need. The available topologies depend on the source checkout. Run `.venv/bin/anakim-layout --help` for all flags.

```bash
mkdir -p build
run=$(mktemp -d build/sweeps.XXXXXX)
.venv/bin/anakim-layout --category ota opamp bandgap ldo --refine-wires --batch-size 16 --out "$run/analog"
.venv/bin/anakim-layout --modules --out "$run/modules"
.venv/bin/anakim-layout --pdk icsprout55 --all --batch-size 64 --out "$run/ics55"
.venv/bin/anakim-layout --out "$run/representatives"
.venv/bin/anakim-layout --all --batch-size 64 --jobs 6 --out "$run/full"
.venv/bin/python -m anakim_layout.verification.sweep --extremes --jobs 6 --out "$run/extremes"
```

The default run picks [one example per available class](../src/anakim_layout/config/representatives.json) with [process overrides](../src/anakim_layout/config/process_representatives.json). `--all` builds one sizing per supported topology and process. See [parameter coverage](parameters.md) for additional sizes. Use `--templates` only for checkouts with registered templates awaiting publication.

## Read the verification evidence

The CLI returns a nonzero status on failure. Check `summary.json`, `index.csv` and the block's `result.json`. Each block keeps its GDS, reference and extracted netlists, LVS database and logs. A shared DRC run records `drc.batch` relative to the output root. Follow it for the array GDS, markers, logs and member offsets. Every marker fails the batch. Use `--batch-size 1` to isolate a violation.

Representative and full sweeps deliberately introduce faults on each process. Their expected failures appear in `negative_controls`. A single-topology run skips those controls. The [physical scope](scope.md) explains device omissions. The [release report](release/README.md) covers per-finger checks, passive tolerances and the archived deck versions. [Paired simulations](postlayout/families/README.md) test the verified layout with extracted interconnect.

For archived results see the [area study](expanded/area.md), [analog refinement](analog/README.md), [original layouts](../layouts/index.csv), [ALIGN comparison](align/README.md) and [optimized examples](optimized/README.md).
