"""Process data. Lengths are integer nm. Layer names follow gLayout: met2 is the first full routing metal."""

from dataclasses import dataclass


@dataclass(frozen=True, eq=False)
class Resistor:
    """Each strip contributes ends + per_um * length to the nominal resistance."""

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


@dataclass(frozen=True)
class FinFET:
    fin_pitch: int
    fin_width: int
    gate_pitch: int
    max_fins: int
    sdt_width: int
    active_end: int  # Extension past either outer source/drain contact centre
    lig_height: int
    met2_space: int


@dataclass(frozen=True, eq=False)
class Isolation:
    """Well spacing and optional deep-well offsets from the NMOS body tap, in nm."""

    well_space: int
    pwell_edge: int | None = None
    deep_edge: int | None = None
    deep_tap: int | None = None
    substrate_tap: int | None = None
    nwell_edge: int | None = None


@dataclass(frozen=True, eq=False)
class Tech:
    name: str
    mos: Planar | FinFET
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
    well: int  # Well margin around its ring
    isolation: Isolation
    strip_gap: int  # Edge spacing of parallel resistor strips
    resistor_margin: int  # Half pitch allowance for implant and marker spacing
    resistor_overhead: int  # Extra height for terminals in the fold search
    resistors: tuple
    mim: dict | None
    plate: dict
    marker: tuple = (250, 1)  # Non-mask layer marking plate capacitors for LVS

    @property
    def slot(self) -> int:
        return 2 * self.pitch

    @property
    def fin_pitch(self) -> int | None:
        return self.mos.fin_pitch if isinstance(self.mos, FinFET) else None

    @property
    def size_unit(self) -> str:
        return "fin" if self.fin_pitch else "nm"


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
    strip_gap=520, resistor_margin=670, resistor_overhead=5270,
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
    strip_gap=400, resistor_margin=610, resistor_overhead=2900,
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

# FreePDK45 1.4, NCSU base kit. The released VTG models use L=100 nm.
# A 5 nm subset of the 2.5 nm process grid keeps all GDS coordinates in integer nm.
FREEPDK45 = Tech(
    name="freepdk45", length=100, grid=5,
    mos=Planar(poly_gap=35, poly_end=80, gate_space=60, diff_enclosure=20, implant=80,
               contact_pad=140, via_bottom=140, via_top=140, met1_space=90, met2_space=100,
               tap_width=160, tap_implant=40),
    layers={"diff": (1, 0), "tap": (1, 0), "pwell": (2, 0), "nwell": (3, 0),
            "nplus": (4, 0), "pplus": (5, 0), "vtg": (6, 0), "poly": (9, 0), "contact": (10, 0),
            "met1": (11, 0), "via1": (12, 0), "met2": (13, 0), "label": (13, 0),
            "via2": (14, 0), "met3": (15, 0), "via3": (16, 0), "met4": (17, 0),
            "via4": (18, 0), "met5": (19, 0), "polyres": (250, 2)},  # Non-mask resistor recognition
    cut={"contact": (65, 75), "via1": (65, 75), "via2": (70, 85), "via3": (70, 85), "via4": (140, 160)},
    # Equal-width horizontal and vertical wires balance matched inputs. Ends
    # enclose via2 by 35 nm, and a double-width supply stays below 270 nm.
    pitch=240, riser=130, riser_end=70, trunk=130, space=100, row_gap=150, cell_gap=240, well=40,
    isolation=Isolation(well_space=225),
    strip_gap=180, resistor_margin=240, resistor_overhead=280,
    # 7.8 ohm/sq poly. Two ends add 75 nm of poly and two parallel banks of 8 ohm contacts.
    resistors=(Resistor("RHI", {w: (16 / n + 7.8 * 75 / w, 7800 / w)
                                for n, w in ((1, 80), (2, 220), (4, 500), (8, 1060))}, 0.0),),
    # No dedicated MIM layer. Nominal M2-M3 parallel plates with 120 nm of k=2.5 dielectric.
    mim=None,
    plate=dict(area=8.8541878128e-12 * 2.5 / 120e-9 * 1e-12, edge=0.0, side_min=1200,
               side_max=3_000_000, clearance=1500),
)

# ASAP7 r1p7 RVT, real scale. The FIN mask is 7 nm wide. Each fin
# contributes one 27 nm pitch to the drawn ACTIVE height of a finger.
ASAP7 = Tech(
    name="asap7", length=20, grid=1,
    mos=FinFET(fin_pitch=27, fin_width=7, gate_pitch=54, max_fins=12, sdt_width=24,
               active_end=8, lig_height=16, met2_space=36),
    layers={"nwell": (1, 0), "fin": (2, 0), "poly": (7, 0), "gcut": (10, 0),
            "diff": (11, 0), "tap": (11, 0), "nplus": (12, 0), "pplus": (13, 0),
            "lig": (16, 0), "lisd": (17, 0), "sdt": (88, 0), "contact": (18, 0),
            "slvt": (97, 0), "lvt": (98, 0), "sramdrc": (99, 0), "sramvt": (110, 0),
            "met1": (19, 0), "via1": (21, 0), "met2": (20, 0), "label": (20, 2),
            "via2": (25, 0), "met3": (30, 0), "via3": (35, 0), "met4": (40, 0),
            "via4": (45, 0), "met5": (50, 0), "met1res": (250, 2)},
    cut={"contact": (18, 18), "via1": (18, 18), "via2": (18, 18), "via3": (18, 18), "via4": (24, 33)},
    pitch=54, riser=18, riser_end=15, trunk=18, space=36, row_gap=108, cell_gap=108, well=108,
    isolation=Isolation(well_space=108, pwell_edge=216, deep_tap=324, substrate_tap=648, nwell_edge=540),
    strip_gap=36, resistor_margin=54, resistor_overhead=72,
    # Nominal BEOL estimates from Clark et al., Table II. Mark M1 body length only.
    resistors=(Resistor("RHI", {w: (0, 1200 / w) for w in (18, 54, 108)}, 0.0),),
    mim=None,
    plate=dict(area=8.8541878128e-12 * 2.9 / 39.6e-9 * 1e-12, edge=0.0, side_min=300,
               side_max=2_000_000, clearance=54),
)

# ICsprout55 1P6M, revision c8af2746. Anakim uses the 1.2 V standard-Vt
# transistors with drawn L=100 nm. POLYres identifies both P+ strip types.
ICS55_REVISION = "c8af27462417697b366abfd0d438295e0a8517e6"
ICS55_LAYOUT_SCALE = 0.9  # The model wrappers and the StarRC grid scale the drawn geometry.
# ICsprout55 1P6M. Techgen combines the four ICT diffusion definitions in
# N_SOURCE_DRAIN. These Calibre connect layers cover the SVT MOS core.
ICS55_QUANTUS_LAYERS = {
    "FOXA": "nWell,pWell", "N_SOURCE_DRAIN": "nSD,nTap,pSD,pTap",
    "POLY": "npoly,ppoly,ncore_svt_gate,pcore_svt_gate",
    "M1": "M1s", "M2": "M2s", "M3": "M3s", "M4": "M4s", "M5": "M5s", "TM": "M6s", "RDL": "APs",
}
ICS55_QUANTUS_VIAS = {
    "CT_ND": "ndfCT", "CT_PD": "pdfCT", "CT_NP": "npoCT", "CT_PP": "ppoCT",
    "V1": "VA1", "V2": "VA2", "V3": "VA3", "V4": "VA4", "TV": "VA5", "RV": "PAS",
}
ICS55 = Tech(
    name="icsprout55", length=100, grid=5,
    mos=Planar(poly_gap=85, poly_end=180, gate_space=120, diff_enclosure=60, implant=180,
               contact_pad=200, via_bottom=220, via_top=200, met1_space=140, met2_space=200,
               tap_width=240, tap_implant=180),
    layers={"diff": (2, 1), "tap": (2, 1), "dnwell": (7, 1), "nwell": (9, 1),
            "poly": (41, 1), "polyres": (41, 4), "nplus": (52, 1), "pplus": (53, 1),
            "sab": (71, 1), "contact": (72, 1), "met1": (81, 1), "via1": (91, 1),
            "met2": (82, 1), "label": (82, 6), "via2": (92, 1), "met3": (83, 1),
            "via3": (93, 1), "met4": (84, 1), "via4": (94, 1), "met5": (85, 1)},
    cut={"contact": (90, 150), "via1": (90, 140), "via2": (90, 140),
         "via3": (90, 140), "via4": (90, 140)},
    pitch=400, riser=180, riser_end=180, trunk=150, space=200, row_gap=500, cell_gap=540, well=300,
    isolation=Isolation(well_space=1000, pwell_edge=1000, deep_edge=3000, deep_tap=1800,
                        substrate_tap=5600, nwell_edge=4100),
    strip_gap=960, resistor_margin=600, resistor_overhead=800,
    # R = Rs * (0.9 L - 2 dL) / (0.9 W - 2 dW), using the individual
    # rpposab and rppo coefficients from the upstream LVS variable table.
    resistors=(
        Resistor("RHI", {w: (725.7 * 36.6 / (.9*w - 30.2), 725.7 * 900 / (.9*w - 30.2))
                          for w in (400, 800, 1200)}, 2000),
        Resistor("RLO", {w: (0, 10.252 * 900 / (.9*w + 13.2)) for w in (400, 800, 1200)}, 0)),
    # M2 to M3 through IMD3a and IMD3b1, typical ICT. Capacitance per
    # drawn square micrometre, including the 0.9 linear shrink.
    mim=None, plate=dict(area=8.8541878128e-12 * .9**2 * 1e-12 / (50e-9/5 + 70e-9/3),
                         edge=0.0, side_min=1600, stripe_max=8000, gap=800, clearance=600),
)

TECHS = {t.name: t for t in (SKY130, GF180, FREEPDK45, ASAP7, ICS55)}
