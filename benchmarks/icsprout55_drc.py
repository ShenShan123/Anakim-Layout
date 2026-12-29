"""Cross-check verified ICsprout55 blocks with the upstream Calibre DRC deck."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess


DECK = "pv/DRC/ICsprout_CalDRC_55LLULP1233_REV1_0_OS.drc"
SHA256 = "b539945306868efeff7a9ce959f04607a9d0239e6a44c4ddfe84afe34c56ad17"


def block_rules(root):
    """Pin the executable TVF input. Change only the input file and full-chip switches."""
    source = (root / DECK).read_bytes()
    if sha256(source).hexdigest() != SHA256:
        raise ValueError("expected the c8af2746 ICsprout55 DRC deck")
    text = source.decode().replace('LAYOUT PATH "*.gds"', 'LAYOUT PATH "block.gds"')
    text, count = re.subn(r"^(#DEFINE (?:CHIPEDGE_CHECK|Density_rules)\s+)YES", r"\g<1>NO", text, flags=re.M)
    if count != 2 or 'LAYOUT PATH "block.gds"' not in text:
        raise ValueError("unexpected Calibre settings")
    return text


def results(report, name):
    """Require a complete report for the input cell, even when the tool exits zero."""
    top, = re.findall(r"^Layout Primary Cell:\s+(\S+)", report, re.M)
    rules, = re.findall(r"^TOTAL DRC RuleChecks Executed:\s+(\d+)", report, re.M)
    total, = re.findall(r"^TOTAL DRC Results Generated:\s+(\d+)", report, re.M)
    checks = re.findall(r"^RULECHECK (\S+).*TOTAL Result Count =\s+(\d+)", report, re.M)
    if (top != name.upper() or int(rules) != 673 or len(checks) != int(rules)
            or sum(int(n) for _, n in checks) != int(total)):
        raise ValueError(f"incomplete Calibre report for {name}")
    return {rule: int(n) for rule, n in checks if int(n)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdk-root", type=Path, required=True, help="ICsprout55 v2 checkout")
    parser.add_argument("--library", type=Path, required=True, help="verified generator output")
    parser.add_argument("--out", type=Path, required=True, help="new directory for Calibre reports")
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    text = block_rules(args.pdk_root)
    with (args.library / "index.csv").open() as stream:
        rows = [r for r in csv.DictReader(stream) if r["pdk"] == "icsprout55"]
    if not rows or len({r["topology"] for r in rows}) != len(rows) or args.jobs < 1:
        parser.error("expected distinct ICsprout55 blocks and a positive job count")
    args.out.mkdir(parents=True)

    def check(row):
        name = row["topology"]
        gds = (args.library / row["gds"]).read_bytes()
        if (row["passed"] != "True" or sha256(gds).hexdigest() != row["gds_sha256"]
                or not re.fullmatch(r"[a-zA-Z0-9_]+", name)):
            raise ValueError(f"invalid or changed layout for {name}")
        work = args.out / name
        work.mkdir()
        (work / "block.gds").write_bytes(gds)
        (work / "block.drc").write_text(text)
        with (work / "calibre.log").open("w") as log:
            subprocess.run(["calibre", "-drc", "-hier", "block.drc"], cwd=work, stdout=log,
                           stderr=subprocess.STDOUT, timeout=900, check=True)
        violations = results((work / "drc_CAL.SUM").read_text(), name)
        print(name, violations, flush=True)
        return dict(gds_sha256=row["gds_sha256"], violations=violations)

    with ThreadPoolExecutor(args.jobs) as pool:
        blocks = dict(zip((r["topology"] for r in rows), pool.map(check, rows), strict=True))
    passed = sum(not b["violations"] for b in blocks.values())
    report = dict(source_sha256=SHA256, block_deck_sha256=sha256(text.encode()).hexdigest(),
                  rules=673, layouts=len(blocks), passed=passed, blocks=blocks)
    (args.out / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    return int(passed != len(blocks))


if __name__ == "__main__":
    raise SystemExit(main())
