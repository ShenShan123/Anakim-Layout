# One more step after short-wire refinement

We tested whether an agent could improve a layout by asking for one more change after the built-in search. We chose the released SKY130 `tg_mux` after screening row offsets on several blocks. This is a worked example of the feedback an agent needs. It does not measure the success rate of an LLM.

At the same sizing, the compact layout has load resistor RL and capacitor CO below the channel. The upper row holds two transistor banks and the input resistors RA and RB. The built-in `--short-wires` pass exchanges RA and RB. From that result we tried shifting the entire upper row in either direction by one 800 nm slot. The shifts barely moved the mux error. We returned to the unshifted parent and tried putting VSS on CO's bottom plate to reduce loading at OUT.

| Candidate | Parent | Area (µm²) | Channel wire (µm) | OUT parasitic C (fF) | Worst error (mV) | Finer step (mV) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Compact | — | 1,046.570 | 254.395 | 19.831 | 24.0998 | 24.1044 |
| Short | Compact | 1,046.570 | 253.950 | 19.828 | 24.0822 | 24.0868 |
| Shift +1 | Short | 1,047.851 | 253.270 | 19.832 | 24.0817 | 24.0864 |
| Shift −1 | Short | 1,046.570 | 254.750 | 19.831 | 24.0819 | 24.0866 |
| CO bottom to VSS | Short | 1,046.570 | 254.750 | 19.474 | 24.0401 | 24.0446 |

All five passed GDS readback, standalone KLayout DRC (381 rules, zero markers), and LVS. The SKY130 negative controls passed separately. All 15 schematic and extracted pairs reproduced the released functional classification at TT, SS and FF, as did all 15 finer-step pairs. The worst maximum error was always at SS. See the [measurements by condition](mux.csv).

**The choice depends on the goal.** With 2% area headroom, +1 minimizes wire among these five. At unchanged area, the plate change minimizes worst-corner error. Relative to Short it added 0.800 µm of wire and reduced error by 42.1 µV at the standard step and 42.2 µV at the finer step. By contrast, the +1 improvement was only 0.43 µV, smaller than the roughly 4.6 µV change in absolute error under timestep refinement. The plate change and −1 even have identical area and wire totals. Deduplicating by those totals would discard useful choices.

The capacitor kept its terminals, nominal 50 fF and cell geometry. The two plates exchanged net assignments, changing access and routing. Magic's `flat.ext` gives substrate plus incident coupling capacitance at OUT with other nodes held fixed, using [`pex._capacitances`](../../src/anakim_layout/verification/pex.py). This excludes the intentional MIM device and intrinsic transistor capacitance. Magic reported 9 distributed nets out of 78, with no explicit lumping fallback. The simulations use one RC network across device corners. These small simulated differences establish neither silicon performance nor a universal plate rule.

## Reading the visual feedback

![CO wiring before and after the plate swap, alongside the SS output difference during the high measurement window.](mux-feedback.svg)

The two panels show the same rectangle of the Short and Plate GDS files. Clip M2, M3 and VIA2 to `[29700, -820, 32700, 1280]` nm in top-cell coordinates. The left and right M3 access columns lead to the bottom and top plates respectively. The plates themselves are outside these three displayed layers. Compare the VIA2 centers at x = 30,800 and 31,600 nm. The two y coordinates exchange places, and the OUT track extends 800 nm. The [capacitor geometry](../../src/anakim_layout/devices/passives.py) and the per-block `mim_bottom` record identify the two connections.

The plot shows the extracted output difference at SS (125 °C, 1.8 V). For each standard-step `sim/sky130/tg_mux/SS/post/traces.dat`, the first two columns are time and OUT voltage. Linearly interpolate both traces at their combined sample times within 11–12 ns, including the endpoints, and subtract Short from Plate. The time-weighted mean is +42.11 µV. The mean OUT voltage moved closer to its 1.44 V target, reducing the mux error by the same amount. The [measurement routine](../../src/anakim_layout/verification/families.py) integrates over the nonuniform time grid. This comparison uses the recorded simulations and does not establish how well a model can interpret the views.

## Reproduce in a fresh directory

Follow the [post-layout setup](../postlayout/README.md#run-the-checks). The experiment used generator revision `ddc9c2e`, Anakim `6636d55`, gdstk 0.9.62, KLayout 0.29.12, Magic 8.3.720, open_pdks 196b1cb and ngspice 36. Use the compiled SKY130A technology with its adjacent includes.

The shift and plate controls are research experiments. The following single-process harness temporarily supplies a plan to the GDS writer because the current CLI has no plan input. It checks the starting placement against the normal planner and keeps generation, reference construction, readback, DRC and LVS unchanged. The extra recipe in each output root distinguishes variants that share the same `short_wires` flag.

```bash
set -e
mkdir -p build
RUN=$(mktemp -d build/mux-pilot.XXXXXX)
export RUN
.venv/bin/python - <<'PY'
import csv, json, os
from pathlib import Path
from unittest.mock import patch
from anakim_layout import build, circuit, layout, placement as p
from anakim_layout.tech import TECHS
from anakim_layout.verification import controls, klayout

root = Path(os.environ["RUN"])
with open("docs/release/index.csv") as f:
    entry, = (r for r in csv.DictReader(f) if (r["pdk"], r["topology"]) == ("sky130", "tg_mux"))
d, = build.select("mux", {"tg_mux"}, {"sky130"}, entry["design_id"])
t = TECHS[d.pdk]
sources = circuit.source_hashes({"tg_mux": "mux"}, {"tg_mux"})
checks = dict(decks=klayout.deck_info(t), controls=controls.check(t))
(root / "checks.json").write_text(json.dumps(checks, indent=2))

def trial(c, tech, cache=None, **options):
    pairs = p.match_block(c, common_centroid=True)
    banks = {b.bank: b for b in p._banks(c.mos, tech, pairs)}
    _, _, _, (lo, hi, dx) = p._search(c, tech, None, pairs, banks)
    assert [b.cells[0][0] for b in lo + hi] == ["RL", "CO", "VDD_TAP", "VSS_TAP", "RA", "RB"]
    if options["short_wires"]:
        hi = (*hi[:-2], hi[-1], hi[-2])
    parent = p._rows(lo, hi, dx, tech)
    assert (parent, p.route(parent, c, tech)) == p.plan(c, tech, **options)
    plates, = (a for a in p._plate_options(c, tech, lo + hi) if a["CO"].mim_bottom["CO"] == bottom)
    rows = p._rows((lo[0], plates["CO"]), hi, dx + shift * tech.slot, tech)
    return rows, p.route(rows, c, tech)

for label, shift, bottom in [("compact", 0, "OUT"), ("short", 0, "OUT"),
                             ("plus", 1, "OUT"), ("minus", -1, "OUT"), ("plate", 0, "VSS")]:
    dest = root / label
    dest.mkdir()
    recipe = dict(short_wires=label != "compact", shift_slots=shift, co_bottom=bottom)
    (dest / "recipe.json").write_text(json.dumps(recipe))
    with patch.object(layout, "plan", trial):
        row = build.build(d, dest, short_wires=recipe["short_wires"])
    assert row["passed"] and not circuit.changed_sources({"tg_mux": "mux"}, sources)
    if label == "compact":
        assert row["gds_sha256"] == entry["gds_sha256"]
    print(label, row["gds_sha256"])
PY
```

Run the paired comparisons in the same shell. `--refine` reduces the transient maximum timestep fourfold for both schematic and extracted runs.

```bash
export OPENBLAS_NUM_THREADS=1
sky="$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech"
for candidate in compact short plus minus plate
do
    dir="$RUN/$candidate"
    for mode in sim refined
    do
        options=()
        if [ "$mode" = refined ]; then options=(--refine); fi
        .venv/bin/python -m anakim_layout.verification.postlayout \
          --block "$dir/sky130/mux/tg_mux" --sky130 "$sky" --jobs 3 \
          --out "$dir/$mode" "${options[@]}"
    done
done
```

Compare each block's `result.json` and both `results.csv` files with [mux.csv](mux.csv) by GDS hash, design ID and condition ID. The refined error column comes from the second run. The output capacitance can be read with `pex._capacitances(path.read_text(), {"OUT"})["OUT"]` where `path` points to `sim/sky130/tg_mux/pex/flat.ext` within the candidate root.
