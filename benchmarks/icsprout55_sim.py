"""Replay eight ICsprout55 analog benches in HSPICE with nominal devices from KLayout.

This checks measured finger dimensions, passive values and connectivity.
Both sides use the pre_layout library. No interconnect RC is added.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess

from anakim_layout import circuit, reference
from anakim_layout.tech import ICS55, ICS55_REVISION
from anakim_layout.verification import extraction, families, postlayout


BENCHES = {"ota": ("shared", "tb_dc.sp", "gm_s"), "opamp": ("miller_2stage", "tb_tran.sp", "step_gain"),
           "bandgap": ("dual_pnp", "tb_tran.sp", "ref_v"), "ldo": ("pmos_feedback", "tb_tran.sp", "droop_v")}
TEMPERATURE = {"TT": 25, "SS": 125, "FF": -40}


def devices(c, gds):
    """Use independent schematic leaves or a fresh extraction before parallel reduction."""
    if gds is None:
        yield from reference.elements(c.topology, c.sizes)
        return
    mos, edges, caps = extraction.checked_network(ICS55, gds, c)
    for kind, width, gate, bulk, source, drain in mos:
        yield "M", None, drain, gate, source, bulk, kind, width, 1
    for a, b, value in edges:
        yield "R", None, a, b, value
    for pair, value in caps.items():
        yield "C", None, *sorted(pair, key=str), value


def bench(c, dut, model, gds):
    """Keep ideal bias sources, external PNPs and the original stimulus on both sides."""
    folder, filename, _ = BENCHES[c.category]
    template = (dut.parent.parent / folder / filename).read_text()
    template = template.replace("$top" if c.category == "ota" else folder, c.topology)
    data, stop = template.split(".ENDDATA")
    params = data.split(".DATA candidates rid ")[1].split()
    row = "1 " + " ".join(str(c.sizes[key]) for key in params)
    lines = [line for line in dut.read_text().splitlines() if line.startswith((".subckt", ".model", "E", "Q"))]
    if set(c.left_out) != {line.split()[0] for line in lines if not line.startswith(".")}:
        raise ValueError(f"unhandled external element in {c.topology}")

    def node(n):
        return f"net_{n}" if isinstance(n, int) else n

    for i, (kind, _, *args) in enumerate(devices(c, gds)):
        if kind == "M":
            d, g, s, b, polarity, width, count = args
            pins = " ".join(map(node, (d, g, s, b)))
            lines.append(f"X{i} {pins} {model['models'][polarity]} L={ICS55.length}n W={width}n nf=1 mr=1 M={count}")
        else:
            a, b, value = args
            lines.append(f"{kind}{i} {node(a)} {node(b)} {value:.15g}")
    return "\n".join([*lines, f".ends {c.topology}", data.rstrip(), row, ".ENDDATA" + stop])


def measure(work, c, temp):
    if "job concluded" not in (work / "result.lis").read_text():
        raise ValueError(f"HSPICE did not finish in {work}")
    table = work / ("result.ms0" if c.category == "ota" else "result.mt0")
    tokens = table.read_text().split()
    end = tokens.index("alter#") + 1
    values = dict(zip(tokens[tokens.index("index"):end], map(float, tokens[end:]), strict=True))
    if values["row_id"] != 1 or values["temper"] != temp or not all(map(math.isfinite, values.values())):
        raise ValueError(f"incomplete measurements in {work}")
    if c.category == "ota":
        gm = (values["i_hi"] - values["i_lo"]) / .002
        return gm, gm >= 1e-6
    stats = families.dataset()[2].metrics(c.category, values, 1.2)
    return stats[BENCHES[c.category][2]], stats["functionality"] == "functional"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--models", type=Path, help="ICsprout55 v2 checkout containing model/hspice")
    parser.add_argument("--jobs", type=int, default=1)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", action="store_true", help="write decks for a separate licensed host")
    mode.add_argument("--collect", action="store_true", help="check deck identity and read existing result files")
    args = parser.parse_args()
    model = json.loads((circuit.ANAKIM / "configs/pdks/icsprout55.json").read_text())
    root = (args.models or circuit.ANAKIM / "pdks/icsprout55" / ICS55_REVISION).resolve()
    if model["revision"] != ICS55_REVISION or model["length_nm"] != ICS55.length or model["nominal_vdd_v"] != 1.2:
        parser.error("wrong ICsprout55 process profile")
    for name in model["files"]:
        if sha256((root / name).read_bytes()).hexdigest() != model["sha256"][name]:
            parser.error(f"model checksum mismatch for {name}")
    cards = root / model["files"][0]
    families.dataset()
    with (args.library / "index.csv").open() as stream:
        blocks = [r for r in csv.DictReader(stream) if r["pdk"] == ICS55.name and r["category"] in BENCHES]
    if not blocks or args.jobs < 1:
        parser.error("expected ICsprout55 analog layouts and a positive job count")
    if not args.collect:
        args.out.mkdir(parents=True)
    jobs = []
    reports = [json.loads((args.library / row["report"]).read_text()) for row in blocks]
    conditions = postlayout.conditions(reports, TEMPERATURE)
    for row, info in zip(blocks, reports, strict=True):
        dut, gds = circuit.ANAKIM / info["source"], args.library / row["gds"]
        if (any(info[k] != row[k] for k in ("pdk", "topology", "category", "design_id", "gds_sha256"))
                or info["model_revision"] != ICS55_REVISION or not info["passed"]
                or not info["lvs"]["clean"] or not info["drc"]["clean"]
                or sha256(gds.read_bytes()).hexdigest() != info["gds_sha256"]
                or sha256(dut.read_bytes()).hexdigest() != info["source_sha256"]):
            raise ValueError(f"unverified or stale inputs at {gds}")
        c = circuit.load(row["topology"], ICS55.name, info["sizes"])
        reference.check_instances(c)
        decks = [bench(c, dut, model, path) for path in (None, gds)]
        for corner, temp in TEMPERATURE.items():
            source = conditions[info["design_id"], corner]
            if float(source["temperature_c"]) != temp or float(source["vdd_v"]) != model["nominal_vdd_v"]:
                raise ValueError(f"unexpected condition for {c.topology} at {corner}")
            header = (f"* ICsprout55 {c.topology} {corner}\n.temp {temp}\n.param vd=1.2\n"
                      f".option icsweep=0 measdgt=10 measfail=1\n.lib '{cards}' {model['corners'][corner]}\n"
                      f".lib '{cards}' pre_layout\n")
            work = args.out / c.topology / corner
            for side, deck in zip(("schematic", "extracted"), decks, strict=True):
                path = work / side / "deck.sp"
                if args.collect:
                    if path.read_text() != header + deck:
                        raise ValueError(f"deck changed at {path}")
                else:
                    path.parent.mkdir(parents=True)
                    path.write_text(header + deck)
            jobs.append((c, source, info["gds_sha256"]))
    if args.prepare:
        return 0

    def compare(job):
        c, source, digest = job
        corner = source["corner"]
        work = args.out / c.topology / corner
        sides = (work / "schematic", work / "extracted")
        if not args.collect:
            for path in sides:
                with (path / "console.log").open("w") as log:
                    subprocess.run(["hspice", "-i", "deck.sp", "-o", "result"], cwd=path,
                                   stdout=log, stderr=subprocess.STDOUT, check=True, timeout=300)
        (a, ok), (b, passed) = [measure(path, c, TEMPERATURE[corner]) for path in sides]
        metric = BENCHES[c.category][2]
        released = float(source[metric])
        if not math.isclose(a, released, rel_tol=.001, abs_tol=1e-9) or ok != (source["functionality"] == "functional"):
            raise ValueError(f"schematic replay disagrees with release for {c.topology} at {corner}")
        return dict(topology=c.topology, corner=corner, design_id=source["design_id"], condition_id=source["condition_id"],
                    gds_sha256=digest, metric=metric, released=released, schematic=a, extracted=b,
                    schematic_functional=ok, extracted_functional=passed)

    with ThreadPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(compare, jobs))
    postlayout._csv(args.out / "measurements.csv", rows)
    print(f"{len(rows)} paired measurements")
    return int(any(not r["schematic_functional"] or not r["extracted_functional"] for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
