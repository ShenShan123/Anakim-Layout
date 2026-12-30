"""Check a complete change against its base, allowing multiple commits per task."""

from pathlib import Path
import subprocess
import sys


DERIVED = {
    "src/anakim_layout/devices/mos.py",
    "src/anakim_layout/tech.py",
    "src/anakim_layout/verification/decks/asap7.drc",
    "src/anakim_layout/verification/decks/gf180mcu.drc",
    "src/anakim_layout/verification/decks/sky130.lydrc",
}


def required_records(changed):
    if any(p.startswith("src/") or p == "pyproject.toml" for p in changed):
        yield "CHANGELOG.md"
    if DERIVED.intersection(changed):
        yield "licenses/NOTICE.txt"


if __name__ == "__main__":
    base, = sys.argv[1:]
    changed = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", "-z", base, "HEAD"],
                                      text=True).split("\0")
    for path in required_records(changed):
        if path not in changed or not Path(path).read_text().strip():
            sys.exit(f"Missing update to {path}")
