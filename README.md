# Anakim-Layout

Turn a sized [Anakim](https://github.com/ShenShan123/Anakim) circuit into a GDSII layout, check it against the original schematic, and replay the result. This tutorial builds a SKY130 bandgap reference called `emitter_ballast`. You’ll inspect its six pins and try a placement change that saves **2.400 µm of channel wiring** while keeping the pins and block outline fixed.

![The SKY130 bandgap and two equal-scale views of its PMOS devices before and after the edit](docs/agents/bandgap.svg)

**Explore the result first.** Download the [offline review](docs/agents/bandgap.html) and open it in a browser. Select `OUT` to see the connected devices, the extracted load and the voltage trace. Switch between TT, SS and FF to compare the typical, slow and fast device models. The [measurements](docs/agents/bandgap.csv) include the starting layout, the proposed edit and an independent confirmation.

## 1. Set up the physical tools

Run the Bash commands below from the root of this repository. You’ll need Python 3.10 or newer, [uv](https://docs.astral.sh/uv/) and [KLayout](https://www.klayout.de/). The physical checks use the decks shipped with this package. Magic and ngspice are only needed to rerun the electrical experiment in step 5.

```bash
test -x .venv/bin/python || uv venv --python 3.10
uv pip install -e '.[test]'
"${KLAYOUT:-klayout}" -v
```

If KLayout is outside your `PATH`, set `KLAYOUT` to the executable’s absolute path. The example was verified with KLayout 0.29.12.

The generator reads circuit definitions, sizing tables and model metadata from a separate Anakim checkout. If you need a copy, run this once.

```bash
git clone https://github.com/ShenShan123/Anakim.git ../Anakim-main
```

Already have the dataset elsewhere? Set `ANAKIM_ROOT` to the checkout directory. It should contain `circuits/`, `configs/` and both `data/releases/phase1/` and `data/releases/phase5/`. The following commands use the sibling checkout by default.

```bash
export ANAKIM_ROOT="${ANAKIM_ROOT:-$PWD/../Anakim-main}"
ls "$ANAKIM_ROOT/circuits/bandgap/emitter_ballast/dut.sp"
ls "$ANAKIM_ROOT"/data/releases/{phase1,phase5}/graphs.json
```

## 2. Generate and verify

A topology identifies a circuit. Its design ID selects one released set of device sizes. Pinning the ID lets you change placement without changing those sizes.

Keep the same shell open for steps 2–4. Each run gets a fresh directory so that you can compare results later.

```bash
mkdir -p build
run=$(mktemp -d build/bandgap.XXXXXX)
design=004cf04adea6ce5ff3f0fec49d8a618446eb59c12dbe7a85ffc1340fccc3f400
.venv/bin/anakim-layout --pdk sky130 --topology emitter_ballast \
  --design-id "$design" --short-wires --out "$run/base"
block="$run/base/sky130/bandgap/emitter_ballast"
.venv/bin/python -m anakim_layout.views "$block/emitter_ballast.gds" \
  --pdk sky130 --out "$run/view"
echo "$run"
```

Look for **1/1 passed**. Open `$run/view/view.svg` in a browser or `$block/emitter_ballast.gds` in KLayout. The block measures **33.04 × 46.90 µm**. The channel between the device rows contains **152.615 µm** of wiring.

The layout includes three PMOS transistors, four resistors and an output capacitor. Two bipolar transistors and an ideal summing circuit connect through boundary pins. The simulation in step 5 reconnects them on both sides of the comparison.

## 3. Read the evidence

| File | What to look for |
| --- | --- |
| `$run/base/summary.json` | `clean` is true and the number of passing layouts equals the number requested. |
| `$run/base/index.csv` | The design ID matches your selection. Each row points to its GDS and block report. |
| `$block/result.json` | `drc.violations` is empty, `lvs.matched` is true, and `ports_nm` gives each pin’s coordinates in nanometres. |
| `$block/reference.cir` and `extracted.cir` | The independently generated schematic and the circuit KLayout found in the masks. |
| `$block/plan.json` | The inputs, placement and routing needed to rebuild this layout. |

**Design rule checking (DRC)** looks for geometric violations such as metal shapes placed too close together. **Layout versus schematic (LVS)** checks device connectivity against the source. The verifier also checks pin names, finger widths and counts. These are block checks. Full-chip density, fill and foundry signoff are outside their scope.

## 4. Replay the layout and compare an edit

First, rebuild the starting layout from its plan. A successful `cmp` prints nothing. This confirms that both GDS files are byte-for-byte identical.

```bash
.venv/bin/anakim-layout --replay "$block/plan.json" --out "$run/replay"
cmp "$block/emitter_ballast.gds" "$run/replay/sky130/bandgap/emitter_ballast/emitter_ballast.gds"
```

Now replay the [saved edit](docs/agents/bandgap-plan.json). It moves bias transistor 1 to the left, changing the upper row from **2, 1, 3** to **1, 2, 3**. This puts the two matched branches next to each other.

```bash
.venv/bin/anakim-layout --replay docs/agents/bandgap-plan.json --out "$run/edited"
edited="$run/edited/sky130/bandgap/emitter_ballast"
.venv/bin/python - "$block" "$edited" <<'PY'
import json
from pathlib import Path
import sys

before, after = [json.loads((Path(d) / "result.json").read_text()) for d in sys.argv[1:]]
assert before["passed"] and after["passed"]
assert before["design_id"] == after["design_id"]
assert before["bounds_um"] == after["bounds_um"]
assert before["ports_nm"] == after["ports_nm"]
print("Fixed pins", sorted(after["ports_nm"]))
print("Wire saved", (before["routing_length_nm"] - after["routing_length_nm"]) / 1000, "µm")
PY
```

Expect six fixed pins and **2.4 µm** saved. The edited wire length is **150.215 µm**. To judge the electrical effect, compare simulations that include the resistance and capacitance (RC) extracted from each layout.

## 5. Optional — run the full-RC experiment

[The Python example](examples/bandgap.py) supplies one guided placement decision. It runs locally without a model service. It builds its own baseline, tries the edit, checks the pins and rebuilds the finalist for a fresh confirmation.

You need ngspice, a headless Tcl build of Magic with `extresist`, the compiled SKY130A technology files, and the [matching Anakim model cards](https://github.com/ShenShan123/Anakim/blob/main/pdks/README.md). The recorded run used Magic 8.3.720 and ngspice 36.

Set `PDK_ROOT` to an installed open_pdks tree containing `sky130A/libs.tech/magic/sky130A.tech`. Alternatively, set `ANAKIM_MAGIC_TECH` to the directory containing that file and its companion includes. Use `MAGIC` to select a compatible executable if you have more than one installation.

```bash
uv pip install -e '.[test,simulation]'
export OPENBLAS_NUM_THREADS=1 ANAKIM_EXTRACTOR=magic ANAKIM_SIMULATOR=ngspice
mkdir -p build
experiment=$(mktemp -d build/bandgap-agent.XXXXXX)
.venv/bin/python examples/bandgap.py --out "$experiment/result"
echo "$experiment/result"
```

Open `review.html` in the printed directory. Compare the `baseline`, `trial` and `confirmed` rows of `measurements.csv` at the same corner. The example requires a reference voltage of at least **270 mV** and supply power of at most **75 µW** at every corner.

| Device corner | Baseline with RC (mV) | Confirmed with RC (mV) | Confirmed power (µW) |
| --- | ---: | ---: | ---: |
| Typical (TT) | 326.438 | 326.430 | 64.547 |
| Slow (SS) | 277.065 | 277.056 | 73.322 |
| Fast (FF) | 357.212 | 357.205 | 59.587 |

The slow corner comes closest to both limits. The edit saved 1.57% of the channel wiring and lowered the reference by about 7–9 µV. Both layouts met the example limits.

## Try another circuit

Start with a five-transistor amplifier. Without `--design-id`, the generator chooses a released sizing. Without `--out`, it prints the location of a fresh run under `build/`.

```bash
.venv/bin/anakim-layout --pdk sky130 --topology ota_5t
.venv/bin/anakim-layout --help
```

Browse the [archived index](docs/release/index.csv) for 7,760 layouts across SKY130, GF180MCU, FreePDK45, ASAP7 and ICsprout55. Choose a row and pass its `pdk`, `topology` and `design_id` together. The available designs depend on your Anakim checkout.

## Check the full analog limits

**83 of 395 analog blocks now have a layout that meets all applicable limits at TT, SS and FF.** The [original archive](docs/analog/qualification/README.md) contains 82 of them. Filter its [index](docs/analog/qualification/index.csv) on `full_pass=True`. The [fixed-size follow-up](docs/analog/banks/README.md) adds the ASAP7 `ag_yan_az` op-amp and compares two placement searches on all 313 original failures. Check the `extractor` column for the scope of the parasitic model.

Use `--refine-wires` with a design ID to try row, port and transistor ordering on that sizing. The generator keeps matched transistors together and checks the routed area. Pins can move. Verify electrical performance on the resulting GDS before accepting a shorter route.

## Troubleshooting

- **Output directory already in use.** Choose a new or empty `--out` directory. Repeat step 2 to create a new `$run`.
- **Missing design or changed plan inputs.** Check `ANAKIM_ROOT` and the release files. For this tutorial, the [tested dataset revision](https://github.com/ShenShan123/Anakim/tree/5301fa3d6f79edefe3e0b7e7e70e104802c2b8c2) provides a reproducible starting point.
- **Physical check failed.** Inspect `drc.log`, `drc.lyrdb` and `lvs.log` in the block directory. Open the marker database alongside the GDS in KLayout to locate rule violations.
- **Extraction failed.** Find `magic.log` under the experiment’s `worker/jobs/` directory. If the technology fails to load, check the Magic version and the technology include files before rerunning in a fresh directory.

[Changelog](CHANGELOG.md) · [License](LICENSE) · [Third-party notices](licenses/NOTICE.txt)
