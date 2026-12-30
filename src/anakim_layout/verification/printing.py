"""Run SPICE .print benches in HSPICE or Spectre and retain the measured samples."""

import re

import numpy as np

from . import families, ota, tools


def _table(block, simulator):
    lines = block.strip().lower().splitlines()
    if simulator == "spectre":
        axis, *labels = lines[0].split()
        start = 1
    else:
        # HSPICE puts the negative terminals of differential probes in
        # a third header row, aligned with the positive terminals above.
        axis, *kinds = lines[0].replace("volt db", "vdb").split()
        names = list(re.finditer(r"\S+", lines[1]))
        if not names or len(names) != len(kinds) or len(lines) < 3:
            raise ValueError("invalid HSPICE header")
        start = 2 if re.match(r"\s*[-+.\d]", lines[2]) else 3
        labels = []
        for i, (kind, name) in enumerate(zip(kinds, names)):
            op = {"voltage": "v", "current": "i", "vdb": "vdb"}[kind]
            stop = names[i+1].start() if i+1 < len(names) else None
            minus = lines[2][name.start():stop].strip() if start == 3 else ""
            nodes = name[0] + ("," + minus if minus else "")
            labels.append(f"{op}({nodes})")
        if axis == "volt":
            axis = "dc"
    data = np.array([[float(v) for v in line.split()] for line in lines[start:]])
    if data.ndim != 2 or not labels or data.shape[1] != len(labels) + 1 or not np.isfinite(data).all():
        raise ValueError("invalid simulator print table")
    return axis, labels, data


def tables(text, simulator, analyses, temp):
    """Validate the temperature, analysis axes and requested signal order."""
    temperatures = re.findall(r"\btemp=\s*([+\d.eE-]+)", text)
    if not temperatures or any(float(t) != temp for t in temperatures):
        raise ValueError("missing or wrong simulator temperature")
    blocks = re.findall(r"^x[ \t]*\n(.*?)^y[ \t]*$", text, re.M | re.S)
    if len(blocks) != len(re.findall(r"^x[ \t]*$", text, re.M)):
        raise ValueError("truncated simulator print table")
    output = []
    parts = iter(blocks)
    for sweep, signals in analyses:
        expected = {"dc": "dc", "tran": "time", "ac": "freq"}[sweep[0]]
        remaining = [s.lower() for s in signals]
        columns = []
        while remaining:
            block = next(parts, None)
            if not block:
                raise ValueError("missing simulator print data")
            axis, labels, data = _table(block, simulator)
            if axis != expected or remaining[:len(labels)] != labels:
                raise ValueError(f"unexpected {axis} probes {labels}")
            # Wide tables split across pages. Require identical scales.
            if not columns:
                columns.append(data[:, 0])
            elif not np.array_equal(columns[0], data[:, 0]):
                raise ValueError("inconsistent simulator print axes")
            columns.extend(data.T[1:])
            remaining = remaining[len(labels):]
        output.append(np.column_stack(columns))
    if next(parts, None) is not None:
        raise ValueError("unexpected extra simulator print data")
    return output


def _run(work, name, fixture, analyses, simulator, exe, temp, timeout=600):
    lines = list(fixture)
    if simulator == "hspice":
        lines += [".option ingold=2 numdgt=10 nopage brief=1 post=0",
                  ".option kcltest=1 absvdc=1e-10 relvdc=1e-9 dv=0.1"]
    else:
        lines += [".option ingold=2 numdgt=15", "simulator lang=spectre",
                  "accuracy options reltol=1e-7 vabstol=1e-10 iabstol=1e-15 gmin=1e-14",
                  "simulator lang=spice"]
    for sweep, signals in analyses:
        if sweep[0] == "tran":
            # Limit the output interval as well as the internal time step.
            step = min(sweep[1], sweep[4], key=families._number)
            sweep = ["tran", step, *sweep[2:]]
            if simulator == "hspice":
                lines.append(".option delmax=" + sweep[4])
                sweep = sweep[:3] + sweep[5:]
        lines += ["." + " ".join(sweep), ".print " + sweep[0] + " " + " ".join(signals)]
    deck = work / f"{name}.sp"
    deck.write_text("\n".join([*lines, ".end", ""]))
    if simulator == "hspice":
        command = [exe, "-i", deck.name, "-o", name]
    else:
        command = [exe, "+spice", deck.name, "-raw", name + ".raw"]
    log = tools.run(work, name + ".console", command, timeout=timeout)
    if simulator == "hspice":
        report = work / f"{name}.lis"
        text = report.read_text(errors="replace")
        success = "job concluded" in text and not re.search(r"\*\*error\*\*|job aborted", text, re.I)
    else:
        report = work / f"{name}.print"
        success = re.search(r"spectre completes with 0 errors", log) and "FATAL (" not in log
        text = report.read_text(errors="replace") if success else ""
    if not success:
        raise RuntimeError(f"{simulator} did not finish cleanly, inspect {work / name}")
    try:
        return tables(text, simulator, analyses, temp)
    except (ValueError, IndexError, KeyError) as exc:
        raise ValueError(f"invalid measurements in {report}: {exc}") from exc


def _nodes(text):
    # Periods in Magic's wire segments conflict with SPICE hierarchy.
    return re.sub(r"(?<=\w)\.([tn]\d+)\b", r"__\1", text.replace("#", "__hash"))


def simulate_ota(work, c, cards, dut, vdd, temp, simulator, exe):
    work.mkdir(parents=True)
    for name, measurements in (
        ("linear", [("dc", "dc Vdiff -1m 1m 1m", ["i(Vout)", "i(Vsup)"]),
                    ("ac", "ac dec 12 1 1e12", ["vdb(out)"])]),
        ("rail", [("rail", "ac lin 2 1k 2k", ["vdb(out)"])]),
        ("pulse", [("pulse", "tran 0.1n 3n 0 0.1n", ["v(out)"])]),
    ):
        lines = ota.fixture(c, cards, _nodes(dut), vdd, temp, pulse=name == "pulse", rail=name == "rail")
        analyses = [(sweep.split(), signals) for _, sweep, signals in measurements]
        for (file, _, _), data in zip(measurements, _run(work, name, lines, analyses, simulator, exe, temp), strict=True):
            if file == "rail":
                # Spectre requires distinct AC endpoints. Score only 1 kHz.
                expected = [1000, 1500, 2000] if simulator == "spectre" else [1000, 2000]
                if not np.array_equal(data[:, 0], expected):
                    raise ValueError("incomplete AC rail sweep")
                data = data[:1]
            np.savetxt(work / f"{file}.dat", data)
    return ota.measurements(work, vdd)


def simulate_family(work, c, cards, dut, probes, vdd, temp, simulator, exe, *, refine=False):
    work.mkdir(parents=True)
    lines, sweep, signals, measures = families.fixture(
        c, cards, _nodes(dut), {n: _nodes(pin) for n, pin in probes.items()}, vdd, temp,
        refine=refine, behavior=lambda line: line)
    # Reconstruct the two-tone products and supply power from measured vectors.
    vectors = list(dict.fromkeys(part for sig in signals for part in sig.lstrip("-").split("*")))
    if any(not re.fullmatch(r"[vi]\([^)]+\)", v) for v in vectors):
        raise ValueError(f"unsupported probe expression in {signals}")
    data, = _run(work, "functional", lines, [(sweep, vectors)], simulator, exe, temp,
                 timeout=3600 if c.category == "transmitter" else 600)
    columns = dict(zip(vectors, data.T[1:], strict=True))
    traces = []
    for signal in signals:
        product = np.prod([columns[v] for v in signal.lstrip("-").split("*")], axis=0)
        traces.append(-product if signal.startswith("-") else product)
    np.savetxt(work / "traces.dat", np.column_stack([data[:, 0], *traces]))
    return families.measurements(work, c, vdd, sweep, signals, measures)
