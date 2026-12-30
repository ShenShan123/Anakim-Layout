"""Check arrays of isolated, grid-aligned blocks with the packaged block DRC decks."""

from datetime import datetime
import json
import math
import re
from struct import pack

import gdstk

from . import klayout

# The writer uses a fixed GDS timestamp. Compare whole BGNSTR..ENDSTR bodies
# before sharing a device definition, including any nested SREFs and AREFs.
_DATE = (2000 - 1900, 1, 1, 0, 0, 0)
_STRUCTURE = pack(">14H", 28, 0x0502, *_DATE, *_DATE)
_ENDLIB = b"\x00\x04\x04\x00"


class BlockArray:
    """Keep all block shapes, translations and labels, with 100 µm between blocks."""

    def __init__(self):
        self.library = gdstk.Library(unit=1e-6, precision=1e-9)
        self.top = self.library.new_cell("BLOCK_ARRAY")
        self.cells = {}
        self.x = self.y = self.height = 0
        self.count = 0

    def add(self, path):
        lib = gdstk.read_gds(str(path))
        cell, = lib.top_level()
        raw = path.read_bytes()
        if not raw.endswith(_ENDLIB) or (lib.unit, lib.precision) != (self.library.unit, self.library.precision):
            raise ValueError("invalid GDS library for array")
        bodies = raw[:-len(_ENDLIB)].split(_STRUCTURE)[1:]
        parts = {body[4:int.from_bytes(body[:2], "big")].rstrip(b"\0").decode(): body for body in bodies}
        if len(bodies) != len(lib.cells) or parts.keys() != {part.name for part in lib.cells}:
            raise ValueError("unexpected GDS structures or timestamp")
        for part in lib.cells:
            if part is cell:
                continue
            if part.name in self.cells:
                if self.cells[part.name][0] != parts[part.name]:
                    raise ValueError(f"different cell definitions for {part.name}")
            else:
                self.cells[part.name] = parts[part.name], part
                self.library.add(part)
        for part in lib.cells:
            for ref in part.references:
                ref.cell = self.cells[ref.cell_name][1]

        (left, bottom), (right, top) = cell.bounding_box()
        width = math.ceil(right) - math.floor(left) + 100
        if self.x + width > 3000:
            self.x, self.y, self.height = 0, self.y + self.height, 0
        dx, dy = self.x - math.floor(left), self.y - math.floor(bottom)
        for shape in cell.polygons + cell.paths:
            self.top.add(shape.translate(dx, dy))
        for ref in cell.references + cell.labels:
            x, y = ref.origin
            ref.origin = x + dx, y + dy
            self.top.add(ref)
        self.height = max(self.height, math.ceil(top) - math.floor(bottom) + 100)
        self.x += width
        self.count += 1
        return dx, dy

    def write(self, path):
        if not self.count:
            raise ValueError("empty DRC array")
        self.library.write_gds(str(path), timestamp=datetime(2000, 1, 1))


def run_lvs(tech, work, cases, *, library=False):
    """Run one comparison per schematic with a single KLayout startup."""
    files = []
    for stem, _ in cases:
        if library:
            files.append((stem.with_suffix(".gds"), stem.parent / "reference.cir",
                          stem.parent / "lvs.lvsdb", stem.parent / "extracted.cir"))
        else:
            files.append(tuple(stem.with_suffix(ext) for ext in (".gds", ".cir", ".lvsdb", ".extracted.cir")))
    manifest = work / "manifest.json"
    manifest.write_text(json.dumps(files, default=str) + "\n")
    log = work / "lvs.log"
    for _, _, db, ext in files:
        db.unlink(missing_ok=True)
        ext.unlink(missing_ok=True)
    error = klayout._klayout(
        klayout.DECKS / "batch.rb", log, 600 + len(cases) * 2,
        manifest=manifest, deck=klayout.LVS_DECK, process_data=klayout._process_data(tech),
    )
    found = re.findall(r"^RESULT (.*)$", log.read_text(errors="replace"), re.M)
    if error or len(found) != len(cases):
        raise RuntimeError(f"LVS batch failed ({error or 'incomplete report'}) for {manifest}")
    for (stem, circuit), (gds, sch, db, ext), text in zip(cases, files, found, strict=True):
        groups = klayout.finger_groups(circuit, tech)
        result = klayout.read_result(text, groups, circuit.ports, sch, db, ext, fin_pitch=tech.fin_pitch)
        if klayout.retryable_mismatch(result) and any(p.kind == "R" for p in circuit.passives):
            # Preserve individual databases for ambiguous resistor ladders.
            result = klayout.lvs(tech, gds, sch.read_text(), groups, circuit.ports,
                                 stem.parent if library else work / stem.name)
        yield result
