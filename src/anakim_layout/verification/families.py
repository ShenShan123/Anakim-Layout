"""Replay the primary Anakim DC and transient benches against either physical core."""

from functools import lru_cache
import json
import re
import sys

import numpy as np

from anakim_layout import reference
from anakim_layout.circuit import ANAKIM, blocks, net_name
from . import rcnet, spice


TWO_TONE = ("voltageamp", "rfstage", "mixer", "lna", "pa", "receiver")


@lru_cache
def dataset():
    """Use the dataset's own scoring and pin bindings from the same checkout as the DUTs."""
    src = ANAKIM / "src"
    if not (src / "anakim").is_dir():
        raise ValueError("non-OTA simulations require the Anakim source checkout")
    sys.path.insert(0, str(src))
    try:
        from anakim.performance import arrays, benchmarks, interfaces
        from anakim.simulation import benchmarks as benches
    finally:
        sys.path.pop(0)
    if not str(benches.__file__).startswith(str(src) + "/"):
        raise ValueError(f"expected Anakim source under {src}")
    return arrays, benchmarks, interfaces, benches


@lru_cache
def _specs(name):
    path = ANAKIM / f"configs/spaces/{name}.json"
    return json.loads(path.read_text())["circuits"] if path.is_file() else {}


def _behavior(line):
    # HSPICE uses VOL/CUR on dependent sources. ngspice uses a B element.
    name, *args = line.split()
    if name[0] in "EG" and args[2].lower().startswith(("vol=", "cur=")):
        expr = " ".join(args[2:]).split("=", 1)[1].strip("'")
        return f"B{name} {args[0]} {args[1]} {dict(E='V', G='I')[name[0]]}={expr}"
    return line


def _wrapper(c, dut, behavior=_behavior):
    """Wrap the extracted port list in the original interface, restoring every omitted leaf."""
    ports, leaves = reference.source_network(c.topology)
    body, call = dut.rsplit("\nXdut ", 1)
    pins = call.split()[:-1]
    if set(pins) != {"0" if p == "VSS" else p for p in c.ports}:
        raise ValueError("wrong core port binding")
    lines = [body, ".subckt device " + " ".join(ports)]
    lines.append("Xcore " + " ".join("VSS" if p == "0" else p for p in call.split()))
    outside, boundary = set(), set(c.ports)
    for name, fields, resolve in leaves:
        if name not in c.left_out:
            continue
        outside.add(name)
        kind = fields[0][0].upper()
        if kind == "K":
            # The wrapper prefixes each flattened inductor with L. A K card
            # must reference those exact instance names, in winding order.
            prefix = name.removesuffix(fields[0])
            windings = ["L" + net_name(prefix + w) for w in fields[1:3]]
            lines.append(" ".join(["K" + net_name(name), *windings, fields[3]]))
            continue
        count = reference.terminal_count(fields)
        nodes = [net_name(resolve(s)) for s in fields[1:1+count]]
        boundary.update(nodes)
        value = " ".join(fields[1+count:])

        def voltage(match):
            nets = [net_name(resolve(s.strip())) for s in match[1].split(",")]
            return "v(" + ",".join(nets) + ")"

        value = re.sub(r"\bv\(([^)]+)\)", voltage, value, flags=re.I)
        lines.append(behavior(" ".join([kind + net_name(name), *nodes, value])))
    if outside != set(c.left_out):
        raise ValueError("unresolved ideal or external components")
    source = (ANAKIM / "circuits" / c.category / c.topology / "dut.sp").read_text()
    lines.extend(line for line in source.splitlines() if line.lower().startswith(".model "))
    return [*lines, ".ends device"], boundary


def _template(c):
    arrays, benchmarks, _, benches = dataset()
    kind, top = c.category, c.topology
    folder = benches.BASE.get(kind, benches.BASES.get(kind, "shared"))
    name = "tb_dc.sp" if kind in arrays.SPAN else "tb_tran.sp"
    text = (ANAKIM / "circuits" / kind / folder / name).read_text()
    if kind in TWO_TONE and top in _specs("source_interfaces"):
        spec = _specs("source_interfaces")[top]
        text = text.replace("Xdut ip im a b op om vdd 0 $top", "$connections")
        if text.count("$connections") != 1:
            raise ValueError(f"unexpected two-tone testbench for {top}")
        text = text.replace("$connections", benches.radio_connections(top, spec))
        if spec.get("gear"):
            text = text.replace("runlvl=5 delmax=4p", "method=gear delmax=2p")
    elif kind == "voltageamp":
        pins = ("Edrive drive cm vin 0 1\nXdut drive op vdd 0 $top\nVzero om 0 0"
                if top == "ai_csva" else "Xdut ip im op om vdd 0 $top")
        text = text.replace("$connections", pins)
    elif kind in benchmarks.RESPONSE:
        if top in _specs("git_circuits"):
            pins = benches.bind_response(kind, top)
        else:
            spec = (_specs("blocks")[top] if top in blocks() else
                    _specs("sky_circuits").get(top) or _specs("source_interfaces").get(top)
                    or _specs("source_responses").get(top) or _specs("ampic").get(top) or _specs("benchmarks")[top])
            pins = benches.connections(top, spec)
            if spec.get("startup"):
                text = text.replace("500n SWEEP", "500n UIC SWEEP")
            if spec.get("refined"):
                text = benches.finer(text)
        text = text.replace("$connections", pins)
    return text


def _probe(expr, c, probes, boundary):
    """Map an internal testbench voltage to one terminal of the verified RC component."""
    def internal(match):
        inst, pin = match.groups()
        name = net_name(pin)
        if name in boundary:
            return match[0]
        if name not in probes:
            raise ValueError(f"cannot locate internal probe {pin} in {c.topology}")
        return f"{inst}.xcore.{probes[name]}"
    if expr == "par('-v(vdd)*i(Vsup)')":
        return "-v(vdd)*i(vsup)"
    if product := re.fullmatch(r"par\('(v\(out\)\*v\(ref\w+\))'\)", expr):
        return product[1]
    return re.sub(r"\b(x\w+)\.(\w+)", internal, expr, flags=re.I).lower()


def _number(value):
    unit = {"p": 1e-12, "n": 1e-9, "u": 1e-6}
    if value[-1] in unit:
        return float(value[:-1]) * unit[value[-1]]
    return float(value)


def fixture(c, cards, dut, probes, vdd, temp, *, refine=False, behavior=_behavior):
    params = " ".join(f"{name}={value}" for name, value in c.sizes.items())
    template = _template(c)
    iterations = "itl1=5000"
    if sum(m.fingers for m in c.mos) >= 256 and c.category in dataset()[0].SPAN:
        limit = re.search(r"\bitl1=\d+", template)
        if not limit:
            raise ValueError(f"missing iteration limit for {c.category}")
        iterations = limit[0] + " itl2=120"
        if dut.startswith(".subckt flat "):
            dut = rcnet.dc_network(dut)
    core, boundary = _wrapper(c, dut, behavior)
    lines = [f"* {c.pdk} {c.topology} functional bench", cards, f".temp {temp}", f".param vd={vdd} {params}",
             f".option reltol=1e-6 abstol=1e-14 vntol=1e-9 {iterations}", *core]
    if c.category == "bandgap" or "method=gear" in template:
        # The ideal clamped summer can stall trapezoidal integration at startup.
        lines.append(".option method=gear maxord=2")
    measures, signals, sweep = {}, [], []
    for line in template.splitlines():
        if not line or line.startswith("*"):
            continue
        if line.startswith(".measure "):
            _, analysis, name, op, *rest = line.split()
            if name == "row_id":
                continue
            if name in measures or op not in ("min", "max", "find", "avg", "rms", "trig"):
                raise ValueError(f"unsupported measurement {line}")
            vector = _probe(rest[0], c, probes, boundary)
            if vector not in signals:
                signals.append(vector)
            if op == "trig":
                # VCO and transmitter measure ten rising periods after startup.
                if (len(rest) != 9 or not rest[3].startswith("td=")
                        or rest[1:] != ["val=0", "rise=1", rest[3], "targ", rest[0], "val=0", "rise=11", rest[3]]):
                    raise ValueError(f"unsupported timing measurement {line}")
                limits = [_number(rest[3][3:])]
            else:
                limits = [_number(s.split("=")[1]) for s in rest[1:]]
            measures[name] = (signals.index(vector), op, limits)
        elif line.startswith((".dc ", ".tran ")):
            if sweep:
                raise ValueError(f"multiple analyses in {c.category} primary bench")
            sweep = line[1:].split(" SWEEP")[0].split()
        elif line.startswith("X"):
            lines.append(line.rsplit(" ", 1)[0] + " device")
        elif not line.startswith("."):
            lines.append(behavior(line))
    if not sweep or not measures or "$connections" in "\n".join(lines):
        raise ValueError(f"incomplete {c.category} bench for {c.topology}")
    if sweep[0] == "tran":
        step = re.search(r"delmax=(\S+)", template)
        sweep[3:3] = ["0", step[1] if step else sweep[1]]
        if refine:
            sweep[4] = f"{_number(sweep[4]) / 4:.12g}"
    return lines, sweep, signals, measures


def deck(c, cards, dut, probes, vdd, temp, *, refine=False):
    lines, sweep, signals, measures = fixture(c, cards, dut, probes, vdd, temp, refine=refine)
    saved = {}
    for signal in signals:
        for kind, nodes in re.findall(r"([vi])\(([^)]+)\)", signal):
            for node in nodes.split(","):
                saved[f"{kind}({node})"] = None
    lines += [".control", "set wr_singlescale", "set numdgt=13", "save " + " ".join(saved), " ".join(sweep)]
    for i, signal in enumerate(signals):
        lines.append(f"let trace{i} = {signal}")
    lines += ["wrdata traces.dat " + " ".join(f"trace{i}" for i in range(len(signals))), "quit", ".endc", ".end", ""]
    return "\n".join(lines), sweep, signals, measures


def measure(axis, y, op, limits):
    """Interpolate the requested endpoints and integrate over the nonuniform time grid."""
    if limits[0] < axis[0] - 1e-15 or limits[-1] > axis[-1] + 1e-15:
        raise ValueError("measurement outside simulated interval")
    if op == "find":
        return float(np.interp(limits[0], axis, y))
    if op == "trig":
        i = np.flatnonzero((y[:-1] < 0) & (y[1:] >= 0))
        crossings = axis[i] - y[i] * (axis[i+1] - axis[i]) / (y[i+1] - y[i])
        crossings = crossings[crossings >= limits[0]]
        return float(crossings[10] - crossings[0]) if len(crossings) >= 11 else None
    lo, hi = limits
    interior = (axis > lo) & (axis < hi)
    x = np.r_[lo, axis[interior], hi]
    values = np.interp(x, axis, y)
    if op == "min":
        return float(values.min())
    if op == "max":
        return float(values.max())
    if op not in ("avg", "rms") or hi <= lo:
        raise ValueError(f"unsupported measurement {op} {limits}")
    if op == "rms":
        values = values**2
    avg = np.dot(np.diff(x), values[1:] + values[:-1]) / (2 * (hi - lo))
    return float(np.sqrt(avg) if op == "rms" else avg)


def _score(kind, raw, vd):
    arrays, benchmarks, interfaces, _ = dataset()
    if kind in arrays.SPAN or kind in benchmarks.PROBES:
        import pandas as pd
        frame, rail = pd.DataFrame([raw]), pd.Series([vd])
        if kind in TWO_TONE:
            # The release checks the two wanted tones independently of its secondary AC/noise bench.
            radio = benchmarks.radio
            wanted = {key: float(radio.tone(frame, probe).iloc[0])
                      for key, probe in (("tone1_v", "a"), ("tone2_v", "b"), ("im3_v", "im"))}
            ok = radio.functioning(kind, frame, rail).iloc[0]
            return dict(**wanted, supply_power_w=-vd * raw["i_sup"], output_rms_v=raw["v_rms"],
                        functionality="functional" if ok else "nonfunctional")
        if kind in arrays.SPAN:
            values = arrays.transfer(kind, frame, rail).join(arrays.sweep_power(kind, frame, rail))
        elif kind in ("vco", "transmitter"):
            # A tank can fail to sustain eleven crossings. Let the release
            # scorer mask the frequency and keep missing metrics null in JSON.
            values = benchmarks.response(kind, frame.astype(float), rail)
            return {k: None if pd.isna(v) else v for k, v in values.iloc[0].to_dict().items()}
        else:
            values = benchmarks.response(kind, frame, rail)
        return values.iloc[0].to_dict()
    values = interfaces.metrics(kind, raw, vd)
    values.pop("specification")
    if kind == "comparator":
        values["reset_error_v"] = abs(raw["reset_v"])
    if kind == "converter":
        values["settling_shift_v"] = raw["avg_v"] - raw["early_v"]
    if kind == "sampler":
        values["pedestal_v"] = raw["initial_v"] - raw["track_v"]
    return values


def _seeded_dc(work, contents, sweep, probes, guesses, ngspice):
    """Solve each bias independently, using the schematic as Newton's initial guess."""
    # The DC reduction can remove a particular .t junction. Another node on
    # that same Magic wire is adequate for a hint. No voltages are clamped.
    nodes = set()
    for line in contents.split(".subckt flat ", 1)[1].split(".ends", 1)[0].splitlines()[1:]:
        fields = line.split()
        nodes.update(fields[1:5] if line.startswith("X") else fields[1:3])
    roots = {n.split(".")[0].rstrip("#"): n for n in sorted(nodes, reverse=True)}
    pins = {"VDD", "VSS", "VIN", "OUT"}
    internal = [n for n in probes if n not in pins]
    data = np.loadtxt(guesses, ndmin=2)
    if data.shape[1] != len(internal) + 3 or not np.isfinite(data).all():
        raise ValueError("invalid schematic DC guesses")
    traces = []
    for i, (axis, vdd, vin, *values) in enumerate(data):
        hints = {}
        for name, value in zip(internal, values, strict=True):
            node = probes[name]
            if node not in nodes:
                node = roots.get(node.split(".")[0].rstrip("#"))
            if node:
                hints[node] = value
        rails = {"VDD": vdd, "VSS": 0., "VIN": vin}
        for node in sorted(nodes):
            root, dot, _ = node.partition(".")
            if dot and root in rails:
                hints[node] = rails[root]
        initial = [f".nodeset v(xdut.xcore.{n})={v}" for n, v in hints.items()]
        text = contents.replace(".control", "\n".join([*initial, ".control"]))
        text = text.replace(" ".join(sweep), f"dc {sweep[1]} {axis:g} {axis:g} 1")
        point = work / f"point{i}"
        point.mkdir()
        spice.run(point, "functional", text, ngspice)
        traces.append((point / "traces.dat").read_text().strip())
    (work / "traces.dat").write_text("\n".join(traces) + "\n")


def simulate(work, c, cards, dut, probes, vdd, temp, ngspice, *, refine=False, guesses=None):
    work.mkdir(parents=True)
    contents, sweep, signals, measures = deck(c, cards, dut, probes, vdd, temp, refine=refine)
    if guesses is not None and sweep[0] != "dc":
        raise ValueError("DC guesses require a DC sweep")
    if guesses is not None and dut.startswith(".subckt flat "):
        _seeded_dc(work, contents, sweep, probes, guesses, ngspice)
    else:
        if guesses is not None:
            targets = ["v(vdd)", "v(vin)", *(f"v(xdut.xcore.{n.lower()})" for n in probes if n not in c.ports)]
            contents = re.sub(r"^save .*", "save all", contents, flags=re.M)
            contents = contents.replace("\nquit\n", "\nwrdata guesses.dat " + " ".join(targets) + "\nquit\n")
        # The transmitter bench solves two independent distributed RC cores
        # together over 120 ns at a maximum step of 3 ps.
        spice.run(work, "functional", contents, ngspice, timeout=3600 if c.category == "transmitter" else 600)
    return measurements(work, c, vdd, sweep, signals, measures)


def measurements(work, c, vdd, sweep, signals, measures):
    data = np.loadtxt(work / "traces.dat", ndmin=2)
    axis = data[:, 0]
    if (data.shape[1] != len(signals) + 1 or not np.isfinite(data).all()
            or not (np.diff(axis) > 0).all()):
        raise ValueError(f"invalid traces in {work}")
    if sweep[0] == "dc":
        lo, hi, step = map(float, sweep[2:])
        expected = np.arange(lo, hi + step/2, step)
        if len(axis) != len(expected) or not np.allclose(axis, expected):
            raise ValueError(f"incomplete DC sweep in {work}")
    elif (len(axis) < 3 or abs(axis[-1] - _number(sweep[2])) > 1e-15
          or axis[0] > _number(sweep[4]) or np.diff(axis).max() > 1.001 * _number(sweep[4])):
        raise ValueError(f"incomplete transient in {work}")
    # UIC begins with the first transient step. Extend that sample to t=0
    # for the supply power average, the only window starting at zero.
    if "UIC" in sweep and axis[0] > 0:
        data = np.vstack((data[0], data))
        data[0, 0] = 0
        axis = data[:, 0]
    raw = {name: measure(axis, data[:, i+1], op, limits) for name, (i, op, limits) in measures.items()}
    (work / "probes.json").write_text(json.dumps(raw, indent=2, allow_nan=False) + "\n")
    return _score(c.category, raw, vdd)
