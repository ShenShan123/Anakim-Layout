# Physical circuit boundaries

Each layout represents the on-chip devices in a released Anakim circuit. The generator includes every MOS device at its released width and multiplicity. It omits ideal sources, external bipolar devices and off-chip inductors. [scope.json](../src/anakim_layout/config/scope.json) lists the omitted resistors and capacitors with a reason for each instance. A net connecting a drawn device to an omitted one becomes a block pin, including the control inputs of behavioral sources.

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

For the exact boundary of a design, inspect `left_out` and `ports_nm` in its `result.json` alongside `reference.cir`. The index field `functional_corners` records the original schematic's functionality, including its external elements.
