"""Process data. Lengths are integer nm. Layer names follow gLayout: met2 is the first full routing metal."""

from dataclasses import dataclass


@dataclass(frozen=True, eq=False)
class Resistor:
    """One resistor style. Total resistance is ends + per_um * length for each strip, from the foundry model."""

    name: str
    widths: dict  # drawn width in nm: (both end resistances in ohm, ohm per um of length)
    minimum: float  # smallest total resistance in ohm for which this style is used
    sab_area: int = 0  # Minimum salicide block area in nm²


@dataclass(frozen=True)
class Planar:
    """Drawn dimensions for the stacked contacts, shared diffusion and tap rings."""

    poly_gap: int       # Minimum gate edge to contact edge
    poly_end: int       # Poly overhang beyond the active area
    gate_space: int     # Extra poly between the channel and gate contact bar
    diff_enclosure: int
    implant: int
    contact_pad: int    # met1 pad for a contact
    via_bottom: int     # met1 pad for via1
    via_top: int        # met2 pad for via1
    met1_space: int
    met2_space: int
    tap_width: int
    tap_implant: int


@dataclass(frozen=True, eq=False)
class Isolation:
    """Well spacing and concentric offsets from the opening of an NMOS body tap, in nm."""

    well_space: int
    pwell_edge: int
    deep_edge: int
    deep_tap: int
    substrate_tap: int
    nwell_edge: int | None = None


@dataclass(frozen=True, eq=False)
class Tech:
    name: str
    mos: Planar
    length: int
    layers: dict
    grid: int
    cut: dict  # cut size and spacing by via layer
    # Router. A riser is a vertical met3 wire, a trunk a horizontal met2 wire.
    pitch: int  # Riser pitch. Top rows use even columns and bottom rows odd ones, so they never meet.
    riser: int
    riser_end: int  # Riser overhang past a via centre
    trunk: int
    space: int  # met2 and met3 spacing used by the router
    row_gap: int  # Clearance between a guard ring and the devices inside it
    cell_gap: int
    well: int  # N-well margin around its ring
    isolation: Isolation
    strip_gap: int  # Edge spacing of parallel resistor strips
    resistor_margin: int  # Half pitch allowance for implant and marker spacing
    resistors: tuple
    mim: dict
    plate: dict
    marker: tuple = (250, 1)  # Non-mask layer marking plate capacitors for LVS

    @property
    def slot(self) -> int:
        return 2 * self.pitch


SKY130 = Tech(
    name="sky130", length=500, grid=5,
    mos=Planar(poly_gap=60, poly_end=250, gate_space=100, diff_enclosure=60, implant=130,
               contact_pad=330, via_bottom=170, via_top=290, met1_space=170, met2_space=140,
               tap_width=410, tap_implant=130),
    layers={"nwell": (64, 20), "dnwell": (64, 18), "diff": (65, 20), "tap": (65, 44), "poly": (66, 20),
            "contact": (66, 44), "met1": (67, 20), "via1": (67, 44),
            "met2": (68, 20), "via2": (68, 44), "met3": (69, 20), "via3": (69, 44), "met4": (70, 20), "via4": (70, 44),
            "met5": (71, 20), "label": (68, 5), "pplus": (94, 20), "nplus": (93, 44), "npc": (95, 20), "rpm": (86, 20),
            "polyres": (66, 13), "met1res": (67, 13), "mimtop": (89, 44)},
    cut={"contact": (170, 170), "via1": (170, 190), "via2": (150, 170), "via3": (200, 200), "via4": (200, 200)},
    # 260 nm gives 55 nm side enclosure on the 150 nm via. Leave
    # 140 nm between risers and between their ends and met3 pads.
    pitch=400, riser=260, riser_end=165, trunk=280, space=165, row_gap=200, cell_gap=380, well=400,
    isolation=Isolation(well_space=1270, pwell_edge=1200, deep_edge=2800, deep_tap=2300,
                        substrate_tap=7200, nwell_edge=3350),
    strip_gap=520, resistor_margin=670,
    resistors=(
        # sky130_fd_pr__res_high_po_<w>: rcon and rsheet of the width-specific foundry models.
        Resistor("RHI", {350: (589.99, 1112.41), 690: (389.90, 491.36), 1410: (254.77, 230.05), 2850: (130.36, 113.56),
                         5730: (68.05, 56.46)}, 400.0),
        # Two folded LI strips, each with four 9.3 ohm cuts at its external end.
        Resistor("RLO", {1000: (9.3 / 4, 12.8)}, 0.0)),
    # sky130_fd_pr__cap_mim_m3_1: 2 fF/um2 and 0.19 fF/um of perimeter.
    mim=dict(area=2.0e-15, edge=0.19e-15, side_min=2000, side_max=20000, minimum=10e-15, sheet=1.0e10, gap=900, bottom=400,
             cut_in=300, cut_pitch=2000, clear=800, plate_space=1200),
    # Magic tech file: metal2 over metal1, 133.86 aF/um2 plus fringe to the plate below.
    plate=dict(area=133.86e-18, edge=67.05e-18, side_min=1000),
)

GF180 = Tech(
    name="gf180mcu", length=500, grid=5,
    mos=Planar(poly_gap=170, poly_end=240, gate_space=100, diff_enclosure=70, implant=230,
               contact_pad=460, via_bottom=500, via_top=500, met1_space=300, met2_space=300,
               tap_width=360, tap_implant=160),
    layers={"nwell": (21, 0), "dnwell": (12, 0), "lvpwell": (204, 0), "diff": (22, 0), "tap": (22, 0),
            "poly": (30, 0), "contact": (33, 0), "met1": (34, 0), "via1": (35, 0),
            "met2": (36, 0), "via2": (38, 0), "met3": (42, 0), "via3": (40, 0), "met4": (46, 0), "via4": (41, 0),
            "met5": (81, 0), "label": (36, 10), "pplus": (31, 0), "nplus": (32, 0), "sab": (49, 0), "polyres": (110, 5),
            "mimtop": (75, 0), "capmk": (117, 5), "mimlen": (117, 10)},
    cut={"contact": (220, 280), "via1": (260, 360), "via2": (260, 360), "via3": (260, 360), "via4": (260, 500)},
    # A 380 nm landing plus the 280 nm routing clearance.
    pitch=660, riser=380, riser_end=190, trunk=380, space=280, row_gap=400, cell_gap=400, well=500,
    isolation=Isolation(well_space=1400, pwell_edge=1200, deep_edge=4080, deep_tap=2720, substrate_tap=6600),
    strip_gap=400, resistor_margin=610,
    resistors=(
        # ppolyf_u: 350 ohm/sq, width loss 2 x 25.5 nm, 60 ohm.um per terminal.
        Resistor("RHI", {w: (2 * 60 / (w / 1000 - 0.051), 350 / (w / 1000 - 0.051))
                         for w in (800, 1600, 3200, 6400)}, 400.0, sab_area=2_000_000),
        # ppolyf_s: 7.3 ohm/sq, width loss 2 x 7.5 nm, 5 ohm.um per terminal.
        Resistor("RLO", {1000: (2 * 5 / 0.985, 7.3 / 0.985)}, 0.0)),
    # mim_2p0fF: 1.99 fF/um2 and 0.2383 fF/um of perimeter.
    mim=dict(area=1.99e-15, edge=0.2383e-15, side_min=5000, side_max=30000, minimum=56e-15, sheet=9.9e9, gap=900, bottom=700,
             cut_in=600, cut_pitch=2000, clear=900, plate_space=1200),
    plate=dict(area=59.027e-18, edge=49.021e-18, side_min=1000),  # Same dielectric thickness as metal2 over metal1
)

TECHS = {t.name: t for t in (SKY130, GF180)}
