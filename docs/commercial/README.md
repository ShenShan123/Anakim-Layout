# Synopsys and Cadence support

Use HSPICE or Spectre for paired schematic and layout simulations. Import verified GDS into Virtuoso or Custom Compiler and check the exported layout. On ICsprout55, use StarRC or Quantus for interconnect extraction through Calibre.

| Operation | Processes verified here | What the result means |
| --- | --- | --- |
| Virtuoso and Custom Compiler | All five | The exported cells, masks, instance placements and labels match the generated GDS. |
| HSPICE and Spectre with KLayout | All five | Nominal device sizes, connectivity and drawn passives. No interconnect parasitics. |
| HSPICE and Spectre with Magic | SKY130 and GF180MCU | Simulations include the checked wire network and MOS junction geometry. |
| StarRC and Quantus | ICsprout55 | Typical interconnect resistance and capacitance for MOS-only cores. Tested on both released OTAs. |

The default layout build still uses KLayout. The default post-layout flow still uses Magic and ngspice. The commercial tools are optional and require local installations and licenses. This work covers individual blocks. It provides no foundry signoff.

## Setup

Follow the [project setup](../../README.md#setup). Install the sweep extra for in-process KLayout extraction and the simulation extra for non-OTA scoring. Set `ANAKIM_ROOT` to the Anakim source checkout. The [fixed release](../release/README.md) corresponds to Anakim commit `4602f4d8e9112b511a40ab29bec0e1df031903a2`. Install its pinned PDK models as described in that checkout. The tools read the dataset and write to fresh output directories.

```bash
uv pip install -e '.[simulation,sweep,test]'
mkdir -p build
run=$(mktemp -d build/vendor.XXXXXX)
.venv/bin/anakim-layout --topology ota_5t --out "$run/ota"
block="$run/ota/sky130/ota/ota_5t"
```

Load the vendor environments in your shell. The commands use `PATH` or the uppercase executable name as an environment variable, such as `HSPICE`, `SPECTRE`, `STRMIN`, `IMPORTSTREAM`, `CALIBRE`, `STARXTRACT`, `TECHGEN` or `QUANTUS`. Keep the launcher names intact. Several executables are links to a common dispatcher. If QuickCap also provides `StarXtract`, use the driver installed alongside StarRC's `xTractor`.

## Import and verify a layout

```bash
for tool in virtuoso custom-compiler; do
  .venv/bin/python -m anakim_layout.verification.openaccess \
    --tool "$tool" --block "$block" --out "$run/$tool"
done
```

Open the new `anakim` library using the generated `cds.lib` or `lib.defs`. The importers use numeric layer mapping by default. The library contains static geometry and labels. To assign process names, supply `--layer-map FILE` and, for Virtuoso, optionally `--tech-file FILE`. The ICsprout55 files are `techfile/icsprout55.layermap` and `techfile/techfile.tf`. For this kit Virtuoso warned about an unused `DNW6t` entry. Every shape used by the tested OTA survived.

The [driver](../../src/anakim_layout/verification/openaccess.py) runs `strmin` and `strmout` or `importStream` and `exportStream`. It checks both logs and compares `readback.gds` cell by cell. Object order and the starting vertex of a boundary may change. Coordinates, layer and datatype, reference transforms and port text must match. The checks expect the project's polygon-based, 1 nm GDS format. See `result.json` for counts, warnings and hashes.

## Simulate the same design twice

```bash
# Magic extraction and HSPICE, with the compiled Magic technology
.venv/bin/python -m anakim_layout.verification.postlayout \
  --block "$block" --simulator hspice \
  --sky130 "$PDK_ROOT/sky130A/libs.tech/magic/sky130A.tech" \
  --out "$run/magic-hspice"

# Nominal devices on all five processes, including the ICsprout55 Spectre cards
.venv/bin/python -m anakim_layout.verification.postlayout \
  --library "$run/ota" --extractor klayout --simulator spectre \
  --icsprout55 "$ICS55_ROOT" --out "$run/nominal-spectre"
```

Export `ICS55_ROOT` before using the ICsprout55 commands. See [kit setup](#extract-icsprout55-interconnect). Use either `--simulator hspice` or `--simulator spectre` with each extractor. To override an executable, pass `--hspice PATH` or `--spectre PATH`. Use `--corners TT` for one corner. With `--library`, use `--families mux opamp` to select other benches. Each job can check out a license. Start with the default of one job.

The [Magic setup](../postlayout/README.md#run-the-checks) also applies to GF180MCU. The [agent worker](../agents/electrical.md) accepts `ANAKIM_SIMULATOR=hspice` or `ANAKIM_SIMULATOR=spectre` for its Magic comparisons. Set this before starting the session. Changing the simulator invalidates prior electrical evidence.

The runner checks the model revisions, file hashes, GDS, source, release ID and conditions. SKY130 uses a local copy with quoted expressions and mismatch disabled as in the release. ICsprout55 uses each simulator's native cards. The [print reader](../../src/anakim_layout/verification/printing.py) checks completion, temperature, named probes and aligned columns before applying the same [OTA](../postlayout/README.md#checks-and-limitations) or [family](../postlayout/families/README.md) measurement rules as the ngspice flow.

Inspect `summary.json`, `results.csv` and each corner's `result.json`. The `pre/` and `post/` directories contain decks, console output, HSPICE listings or Spectre print tables, and numerical traces. Incomplete evidence, a schematic replay failure or a loss of function returns a nonzero status. A matching functional classification alone does not imply that all performance targets were met.

## Extract ICsprout55 interconnect

Use the [ICsprout55 v2 checkout](https://github.com/openecos-projects/icsprout55-pdk/tree/c8af27462417697b366abfd0d438295e0a8517e6) as `ICS55_ROOT`. Keep `pv/LVS`, `pv/CCI`, `techfile/ict` and `model/spectre`. StarRC also needs the release archive's `techfile/nxtgrd/ICsprout55_TYP.nxtgrd`. HSPICE uses the pinned Anakim model tree, including `model_wrapper2_hsp.lib` and `dio/` for well diodes. Keep these files local. The [checksum list](../../src/anakim_layout/config/icsprout55.json) pins the additional inputs.

```bash
.venv/bin/anakim-layout --pdk icsprout55 --category ota --out "$run/ics"
for extractor in starrc quantus; do
  # Extraction alone
  .venv/bin/python -m anakim_layout.verification.ics55 \
    --block "$run/ics/icsprout55/ota/ota_5t" --extractor "$extractor" \
    --out "$run/$extractor"

  # Fresh extraction followed by paired simulations
  for simulator in hspice spectre; do
    .venv/bin/python -m anakim_layout.verification.postlayout \
      --library "$run/ics" --extractor "$extractor" --simulator "$simulator" \
      --out "$run/$extractor-$simulator"
  done
done
```

The [adapter](../../src/anakim_layout/verification/ics55.py) uses an independent CDL reference. It enables CCI on a copy of the 1P6M Calibre deck, disables the soft well check as directed by the kit for extraction, and requires a correct LVS result. It rejects intentional passives because the project's nominal strips and plate markers lack a qualified CCI device mapping.

- StarRC uses the released TYP grid with supply extraction and bulk layers enabled. Retaining the bulk layers prevents dangling well contacts on these OTAs.
- Quantus uses the installed Calibre query example, Techgen and the probabilistic field solver. Set `QUANTUS_QUERY` if the example is outside `share/extraction/examples/query_cmd`. The working ICT adds the same 0.9 layout scale as the StarRC grid. Quantus combines diffusion layers and leaves MOS bodies on their named nets. Capacitor counts can vary between field solver runs. The driver waits for the output stage and reconciles the DSPF counts with the log.
- Both outputs preserve distributed wires, individual fingers, junction dimensions and the well diode. The checker collapses wire resistance only for the connectivity comparison. The simulation uses the full exported network. Each corner uses the same typical 25 °C RC network with the released device temperature and supply. The MOS model applies its own scale to drawn dimensions.

For extraction alone, read `extraction.json` and the named parasitic netlist (DSPF). For paired runs, look under `icsprout55/<topology>/pex/`. Review the vendor logs. The kit reports warnings inside protected device models. Quantus reports an absent optional properties file. The device dimensions and junction parameters are present in the Calibre netlist. StarRC also reports unused device layers in the kit's general mapping.

## Verified results

[OpenAccess readback](openaccess.csv) · [Paired measurements](measurements.csv)

The [100 comparisons](measurements.csv) include 94 HSPICE and Spectre runs and six ngspice controls. All 100 reproduced the schematic classification. The OTA replays also met the release tolerance for transconductance. In 97 comparisons the extracted circuit retained function. The three exceptions are the same mux condition on three solvers.

| Check | Paired comparisons | Retained function |
| --- | ---: | ---: |
| Nominal five-transistor OTA on five processes, three corners | 30 | 30 |
| Magic OTA and mux on two processes, three corners | 24 | 22 |
| Magic shunt, differential stage, op-amp and bandgap on two processes at TT | 16 | 16 |
| ICsprout55 OTAs with StarRC and Quantus, three corners | 24 | 24 |
| ngspice mux controls with Magic | 6 | 5 |

Both tools preserved all cells, polygons, references and labels in the five `ota_5t` layouts. All 181 default layouts passed KLayout and matched the saved release hashes. Every process rejected the deliberate physical faults.

Both ICsprout55 OTAs retained function at TT, SS and FF in all four extractor and simulator combinations. At TT, HSPICE measured 2.4761 µS on the five-transistor schematic and 2.0177 µS after StarRC extraction. Spectre measured 2.4761 µS and 2.0176 µS with Quantus. The runs include layout-dependent MOS parameters, so the difference cannot be attributed solely to wiring.

The GF180MCU `tg_mux` at SS lost function with Magic extraction. HSPICE, Spectre and ngspice all measured about 266 mV maximum error, above the 264 mV limit at 3.3 V. The schematic measured about 220 mV. The commands correctly returned failure for that comparison. The same mux passed at TT and FF. The SKY130 mux passed at all three corners.

To repeat the Magic checks, build `--topology tg_mux` and run the library command with `--families mux` and both compiled technology files. Repeat on the default representative library with `--families shunt differential opamp bandgap --corners TT`. The CSV gives one primary metric per trace pair. Each row includes the release design, condition and GDS hashes. For StarRC and Quantus it also gives the DSPF hash from that run.

The recorded runs used HSPICE W-2024.09-SP1, Spectre 25.1.0.367.isr9, Virtuoso XStream IC25.1-64b.ISR6.31, Synopsys stream translators W-2024.09-SP1, StarRC W-2024.09-SP3, Quantus 25.1.0-p047 and Calibre 2022.2. The checks use the release's existing functionality rules. Other families, tool releases and process combinations need their own verification.
