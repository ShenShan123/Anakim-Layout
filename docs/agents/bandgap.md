# Optimize a bandgap layout with an agent

**The agent put the two matched PMOS branches next to each other.** Channel wire fell from 152.615 to 150.215 µm. The six pins, access metal and 33.04 × 46.90 µm outline stayed fixed. The worker confirmed the edit with a fresh layout, independent physical checks and three paired simulations with distributed resistance and capacitance (RC).

[Runnable example](../../examples/bandgap.py) · [Offline review](bandgap.html) · [Confirmed plan](bandgap-plan.json) · [Measurements](bandgap.csv)

![The SKY130 bandgap and the same PMOS bank before and after moving transistor 1 to the left](bandgap.svg)

## 1. Reproduce the run

Use the [README example](../../README.md#generate-and-verify) to see the starting layout. The script below also works on its own. It resolves the same SKY130 design ID and builds the baseline in a fresh session.

Install the [simulation dependencies](../postlayout/README.md#run-the-checks). You need KLayout, a headless Tcl build of Magic with `extresist`, the compiled SKY130A technology and ngspice. The Anakim checkout must include its Python sources and the matching model cards. The run below assumes `PDK_ROOT` points to an installed open_pdks tree. Alternatively, set `ANAKIM_MAGIC_TECH` to the directory containing `sky130A.tech` and its includes. Use `MAGIC` to select a specific binary.

```bash
uv pip install -e '.[test,simulation]'
export OPENBLAS_NUM_THREADS=1 ANAKIM_EXTRACTOR=magic ANAKIM_SIMULATOR=ngspice
mkdir -p build
run=$(mktemp -d build/bandgap-agent.XXXXXX)
.venv/bin/python examples/bandgap.py --out "$run/result"
```

Open `$run/result/review.html` locally. Select OUT to see the output resistor and capacitor, the extracted load and the waveform. Switch between typical (TT), slow (SS) and fast (FF) device corners. Select B1 or B8 to follow the matched branches. The viewer shows a waveform only for recorded probes.

To reproduce the final geometry with just the physical tools, use [the saved plan](bandgap-plan.json) from the repository root.

```bash
mkdir -p build
replay=$(mktemp -d build/bandgap-replay.XXXXXX)
.venv/bin/anakim-layout --replay docs/agents/bandgap-plan.json --out "$replay"
```

## 2. Give the agent an objective and limits

The layout includes three PMOS devices, four resistors and a 2 pF output capacitor. The two PNP transistors and the ideal weighted summer are external. The fixture reconnects them for both the schematic and extracted simulations. The reported results apply to that circuit boundary.

The [example](../../examples/bandgap.py) supplies one agent decision so that anyone can replay it without a model service. In a live session, give the agent the same goal and let it choose from the current menu. The worker owns the masks, simulator and evidence.

> Keep the SKY130 emitter-ballast sizing, area and all six pin landings fixed. Inspect the matched PMOS devices and their connections to RE1 and RE8. Choose one legal edit to shorten channel wire. Require an extracted reference of at least 270 mV and supply power of at most 75 µW at TT, SS and FF. Return the evidence and keep the baseline if any check fails.

These limits are teaching examples. Set them from your own specification for another design. The worker budget allows one routed trial, one physical check, one simulation covering all corners and one fresh confirmation in addition to the baseline.

## 3. Choose an edit from the current layout

In the script, `start["best"]` identifies the qualified baseline. Compact and short-wire placement produce identical GDS for this sizing, so the worker keeps one candidate with the compact plan. `session.inspect(parent, net="OUT", views=[])` returns the circuit graph, placement, legal actions and verified evidence. Use `views=["overview"]` to give a visual agent the layout too.

The upper bank starts in the order **2, 1, 3**. Moving bias transistor 1 to the left gives **1, 2, 3**. The agent supplies a hypothesis and picks the exact action returned for this parent. The following excerpts use the variables in the script.

```python
edit, = [a for a in before["actions"]
         if a["action"] == "set_bank" and a["arrangement"] == "adjacent"]
guide = dict(hypothesis="Put branches 2 and 3 together to shorten their wiring.",
             actions=[edit])
search = session.request(dict(op="search", method="guided", parent=parent,
                              guide=guide, promote=False))
```

`guided` ranks the supplied choices first. A larger trial budget can also explore other actions. Here the one-trial budget isolates the bank change. A stale group ID or an edit outside the menu is rejected. A routed preview alone cannot win.

## 4. Check the evidence before promotion

The script checks that the finalist improved on the parent, compares the two results and requires identical pin records. It then asks the worker to rebuild and remeasure the finalist before replacing the incumbent. If the incumbent changed meanwhile, promotion fails.

```python
child = search["finalist"]
comparison = session.compare(parent, child, images=False)
print(comparison["delta"], comparison["incomparable"])
print(comparison["movement"]["ports"]["OUT"])
result = session.promote(child, parent)
print(result.get("promoted"), result["status"])
```

Read `$run/result/measurements.csv` for the baseline, proposed edit and confirmation. The reference is the average OUT voltage from 800 to 1,000 ns. The schematic is identical for both layouts. Each edited value below was reproduced by the fresh confirmation.

| Corner | Schematic (mV) | Baseline with RC (mV) | Confirmed with RC (mV) | Confirmed power (µW) |
| --- | ---: | ---: | ---: | ---: |
| TT | 326.507 | 326.438 | 326.430 | 64.547 |
| SS | 277.156 | 277.065 | 277.056 | 73.322 |
| FF | 357.266 | 357.212 | 357.205 | 59.587 |

The slow corner has the least margin on both limits. Channel wire decreased by 1.57%, while the extracted reference fell by about 7–9 µV. The benefit is shorter wiring at the specified operating limits. This experiment does not establish improved reference accuracy or temperature stability.

The worker checked all 381 SKY130 block rules and matched the layout against the independently flattened schematic. Each extracted circuit had 496 wire resistors and 338 parasitic capacitors. All nine routed nets had distributed resistance. The script prints the verified GDS path. The same directory contains `plan.json`, `result.json` and the physical logs. Under the corresponding job's `simulation/` directory, inspect `electrical.json`, `pex/rc.spice` and the per-corner `pre/` and `post/` traces under `sky130/emitter_ballast/`.

For another circuit, start a new [worker session](worker.md), select the pins that matter to its parent and change the limits to metrics from its [testbench](electrical.md#choose-conditions-and-limits). If no baseline qualifies, inspect `fallback` and its violations. A [local route](local-routing.md) can repair a blocked exit.
