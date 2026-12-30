# Physical circuit boundaries

Each layout represents the on-chip devices in an Anakim circuit. The generator includes every MOS device at its specified width and multiplicity. It omits ideal sources, external bipolar and diode models and off-chip inductors. [scope.json](../src/anakim_layout/config/scope.json) lists the omitted resistors and capacitors with a reason for each instance. A net connecting a drawn device to an omitted one becomes a block pin, including the control inputs of behavioral sources. Only nets reaching drawn devices receive pins. For example, some pass banks use VIN1 as the supply and have no VDD terminal.

| Circuit classes | Drawn devices | External or ideal elements |
| --- | --- | --- |
| OTA, op-amp, delay, mux | Complete device network | Some OTAs receive cascode bias through pins |
| LDO, comparator, DAC, converter | MOS devices and on-chip passives | Ideal control, clock or bias signals and the ideal gate buffer in `buffered_pass` |
| Differential | Both amplifier stages | Ideal link between stages |
| Sampler | Switches, clock inverter and hold capacitor | Source, leakage model and readout buffer |
| Bandgap | PMOS mirror, resistors and output filter | External PNP pair and summing amplifier |
| Sensor | Preamplifier | Strain bridge and readout amplifier |
| Filter | Input switches, section capacitors and resistors | Amplifiers and ideal-node bias components |
| ADC | Resistor ladder, output inverters and capacitors | Comparators and output encoder |
| Buck | Power switches, gate drivers or snubber where present | Controller, off-chip filter, switch-node model and clamps |
| Linearizer, shunt | Repeated MOS stages, tap ladder, local feedback, degeneration and bleed resistors | Behavioral controls where present |
| Flash | Threshold banks, preamplifiers, resistors and output drivers | Ideal comparators where present |
| Resistor DAC | Resistor string or ladder, switches and logic | Behavioral code generator, with each physical control routed to a pin |
| Current DAC, gain bank, power gate | Selection gates, switch networks, current sources, headers, amplifiers and resistors | Behavioral decoding and ideal controls |
| Sensor hub | Bridge resistors, route switches, readout resistors and digital selectors | Behavioral decoding and ideal readout amplifier |
| Imported op-amp, LDO, charge pump | MOS network, compensation and feedback passives | Ideal current bias and voltage sources |
| Bias reference, gain stage, pass bank, current stage, slicer | MOS network and on-chip passives | External junction models and behavioral bias sources |
| Sample bank, clock bank, LC stage, tuning | MOS network and on-chip passives | External junction models, inductors and specified convergence aids |
| Current port, voltage amplifier, RF stage, mixer | MOS network, loads and on-chip coupling or filtering passives | Ideal bias sources, junction models, inductors and winding losses where present |
| LNA, VCO | Amplifying or cross-coupled MOS stages, bias and tank resistors, capacitors | External inductors, winding losses and ideal bias sources |
| PA | Both differential stages and four drain capacitors | Transformers, winding losses, links between windings and bias sources |
| Receiver | Both LNA branches, mixer, filter, cascode and their on-chip passives | Winding networks, ideal biases and two 1 GΩ DC returns |
| Transmitter | Oscillator, buffers, coupling network and PA core | Winding networks, ideal biases and two 25 Ω PA fixture terminations |

In the SKY130 tuning block `blk_at_1182`, the ten 1 Ω resistors `RL2` through `RL11` model the winding resistance of external inductors `L2` through `L11`. These pairs stay outside the block. Their shared internal `wireL*` nodes need no pins. The core retains all 13 MOS devices, six bias resistors and eight capacitors.

The same boundary applies to 36 individual 1 Ω winding resistors in twelve SKY130 `gap_at_*` imports and 142 in 44 `port_at_*` imports. The [scope file](../src/anakim_layout/config/scope.json) names each resistor and its inductor. Each shared `wireL*` node connects only those two components. The [block checks](optimized/windings.csv) cover one released sizing of each import.

In the five `ai_*` RF categories, 45 winding resistors stay with the external inductors. The LNA and oscillator windings have 1 Ω series resistance. The standalone PA uses 12 Ω and the transmitter PA uses 50 Ω. The two 1 Ω links `Rp0` and `Rp1` only join off-block transformer windings. Each PA has six mutual-inductance cards. Their arguments refer to winding instances. The layout checks the ordered winding endpoints and the simulation wrapper restores each coupling with its original coefficient.

For example, the physical PA pins are `CAS`, `VSS` and `PNET1` through `PNET16`. Its schematic `IP`, `IM`, `OP`, `OM` and `VDD` connect through the external network. The transmitter exposes `PP` and `PM` where the drawn coupling capacitors meet the external PA input. The receiver exposes `LP` and `LM` for the two DC returns. Neither winding names nor private `wL*` nodes become pins. See the [verified RF examples](release/README.md).

For the exact boundary of a design, inspect `left_out` and `ports_nm` in its `result.json` alongside `reference.cir`. The index field `functional_corners` records the original schematic's functionality, including its external elements. Unpublished templates have no released corner data.

The [extended ICsprout55 release](icsprout55/extended/README.md) uses the same RF boundary for `ai_rx_coupled` and `ai_tx_match`. The receiver leaves six winding resistors and two 1 GΩ fixture returns outside the block. The transmitter leaves 18 winding resistors, two links and two 25 Ω terminations outside. Both layouts retain the new on-chip matching and coupling devices.
