"""Run the Anakim OTA clamp, small-signal and pulse experiments in ngspice."""

import numpy as np

from . import spice


def _bias(c, vdd):
    """Restore ideal sources excluded from layout at the corresponding boundary pins."""
    sources = {
        "folded_cascode": ["Ebp BP 0 VDD BIAS 1", "Ebn BN 0 VDD 0 0.64"],
        "telescopic": ["Ebn BN 0 VDD 0 0.78", "Ebp BP 0 VDD 0 0.30"],
        "git_alfio_raffc_deg": [f"G25 N12 0 BIAS 0 {1e-5/vdd}"],
        "git_fan_smc_deg": [f"G25 N7 0 BIAS 0 {1e-5/vdd}"],
    }.get(c.topology, [])
    pins = {"IM", "IP", "OUT", "VDD", "VSS"} | {s.split()[1] for s in sources}
    if not any(s.startswith("G") for s in sources):
        pins.add("BIAS")
    if {s.split()[0] for s in sources} != set(c.left_out) or pins != set(c.ports):
        raise ValueError(f"unhandled OTA bias or interface for {c.topology}")
    return sources


def fixture(c, cards, dut, vdd, temp, *, pulse=False, rail=False):
    # The inductor shorts OUT to Vout at DC. Change only the AC excitation to
    # measure the rail response on the same device at the same operating point.
    if pulse:
        load = ["Vdiff diff 0 DC -1m PWL(0 -1m 0.5n -1m 0.6n 1m)", "Rload out mid 1k"]
    else:
        load = [f"Vdiff diff 0 0 AC {int(not rail)}", "Lout out mid 1e12"]
    return [
        f"* {c.pdk} {c.topology} OTA", cards, f".temp {temp}",
        ".option reltol=1e-6 abstol=1e-14 vntol=1e-9 itl1=5000",
        dut, f"Vsup VDD 0 {vdd} AC {int(rail)}", f"Vbias bias 0 {vdd*c.sizes['vb']}",
        f"Vcm cm 0 {vdd*.65}", "Ep ip cm diff 0 0.5", "Em im cm diff 0 -0.5",
        *_bias(c, vdd), f"Vout mid 0 {vdd*.5}", "Cout out 0 0.5p", *load,
    ]


def _deck(c, cards, dut, vdd, temp, pulse):
    if pulse:
        analyses = ["tran 0.1n 3n 0 0.1n", "wrdata pulse.dat v(out)"]
    else:
        analyses = ["dc Vdiff -1m 1m 1m", "wrdata dc.dat i(vout) i(vsup)",
                    "ac dec 12 1 1e12", "wrdata ac.dat vdb(out)",
                    "alter @vdiff[acmag] = 0", "alter @vsup[acmag] = 1",
                    "ac lin 1 1k 1k", "wrdata rail.dat vdb(out)"]
    return "\n".join([*fixture(c, cards, dut, vdd, temp, pulse=pulse),
                      ".control", "set numdgt=13", "set wr_singlescale", *analyses, "quit", ".endc", ".end", ""])


def _fall(freq, db, threshold):
    for i in range(1, len(freq)):
        if db[i - 1] > threshold >= db[i]:
            fraction = (db[i - 1] - threshold) / (db[i - 1] - db[i])
            return float(freq[i - 1] + (freq[i] - freq[i - 1]) * fraction)
    return None


def measurements(work, vdd):
    def table(name, columns, scale=None):
        data = np.loadtxt(work / f"{name}.dat", ndmin=2)
        if (data.shape[1] != columns or not np.isfinite(data).all()
                or not (np.diff(data[:, 0]) > 0).all()
                or (scale is not None and (len(data) != len(scale)
                    or not np.allclose(data[:, 0], scale, atol=1e-15, rtol=1e-8)))):
            raise ValueError(f"invalid or incomplete {name} sweep in {work}")
        return data.T

    _, current, supply = table("dc", 3, [-.001, 0, .001])
    freq, db = table("ac", 2, np.logspace(0, 12, 145))
    _, rail = table("rail", 2, [1e3])
    time, out = table("pulse", 2)
    if (len(time) < 31 or time[0] != 0 or abs(time[-1] - 3e-9) > 1e-15
            or np.diff(time).max() > 1.001e-10):
        raise ValueError(f"incomplete transient in {work}")
    gm = float((current[2] - current[0]) / .002)
    return dict(gm_s=gm, supply_power_w=float(-supply[1] * vdd), gain_db=float(db[0]),
                bw_hz=_fall(freq, db, db[0] - 3.01029995664), unity_hz=_fall(freq, db, 0),
                psrr_1khz_db=float(db[36] - rail[0]),
                pulse_swing_v=float(out[-1] - np.interp(.4e-9, time, out)),
                functionality="functional" if gm >= 1e-6 else "nonfunctional")


def simulate(work, c, cards, dut, vdd, temp, ngspice):
    work.mkdir(parents=True)
    for bench in ("linear", "pulse"):
        spice.run(work, bench, _deck(c, cards, dut, vdd, temp, bench == "pulse"), ngspice)
    return measurements(work, vdd)
