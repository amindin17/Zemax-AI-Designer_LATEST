"""Ready-made optics to drop into the system that is open in OpticStudio.

Every function returns an Optic. Use it in my_interrupt.py with place(...).
Units: millimetres and degrees. Glass names are OpticStudio catalogue names.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from system_design.settings import _num
from system_design.surfaces import INF, CircularAperture, Surface, biconvex_lens, coordinate_break, surface


__all__ = [
    "INF", "Optic", "singlet", "plano_convex", "cemented", "doublet", "asphere", "window",
    "ideal_lens", "marker", "group", "mirror", "fold_mirror", "scan_mirror", "right_angle_prism",
    "grating", "even_asphere_lens", "apochromat_triplet", "relay_doublet", "relay_1to1", "scan_lens",
    "catalog_lens", "thorlabs", "edmund",
]

N_BK7_INDEX = 1.5168  # N-BK7 at 587.6 nm, used to work out radii from a focal length


@dataclass(frozen=True)
class MirrorPose:
    """Signed fold tilt and optional galvo offset about one local axis."""

    axis: str
    fold_deg: float
    scan_deg: float | None = None

    def tilts(self) -> tuple[float, float]:
        offset = self.scan_deg if self.scan_deg is not None else 0.0
        return (_angle("entry tilt", self.fold_deg + offset),
                _angle("exit tilt", self.fold_deg - offset))

    @property
    def command_deg(self) -> float:
        return self.scan_deg if self.scan_deg is not None else self.fold_deg


@dataclass(frozen=True)
class Optic:
    """One optic: the Lens Data Editor rows it needs, in the order light meets them."""

    name: str
    rows: tuple[Surface, ...]
    reflects: bool = False
    catalog: tuple[str, str, bool] | None = None  # (vendor, part number, flipped) for stock lenses
    mirror_pose: MirrorPose | None = None

    @property
    def length_mm(self) -> float:
        """Path length inside the optic, from its first surface to its last."""
        return sum(abs(row.thickness) for row in self.rows[:-1])

    def with_gap(self, air_after_mm: float) -> "Optic":
        """Return this optic followed by the given physical distance in air."""
        gap = _num("air_after_mm", air_after_mm)
        if gap < 0:
            raise ValueError("air_after_mm must be 0 or more.")
        if not self.rows:
            raise ValueError(f"{self.name}: provide explicit lens surfaces for a prescription.")
        last = replace(self.rows[-1], thickness=-gap if self.reflects else gap)
        return replace(self, rows=(*self.rows[:-1], last))

    def prescription_rows(self, direction: int = 1) -> tuple[Surface, ...]:
        """Express the optic's rows in the incoming sequential coordinate frame."""
        if not self.rows:
            raise ValueError(f"{self.name}: provide explicit lens surfaces for a prescription.")
        return tuple(orient_row(row, direction) for row in self.rows)

    def with_mirror_pose(self, pose: MirrorPose) -> "Optic":
        """Place the reflector between two coordinate breaks at its vertex."""
        optical_rows = [row for row in self.rows if row.kind != "coordinate_break"]
        if len(optical_rows) != 1 or optical_rows[0].material != "MIRROR":
            raise ValueError(f"{self.name} needs a single reflecting surface for mirror poses.")
        reflector = optical_rows[0]
        tilt = f"tilt_{_axis(pose.axis)}"
        incoming, outgoing = pose.tilts()
        rows = (
            coordinate_break(name=f"{self.name} tilt in", **{tilt: incoming}),
            replace(reflector, thickness=0.0),
            coordinate_break(name=f"{self.name} tilt out", thickness=self.rows[-1].thickness,
                             **{tilt: outgoing}),
        )
        return replace(self, rows=rows, mirror_pose=pose)

    def flipped(self) -> "Optic":
        """The same lens turned round, so light meets its last surface first."""
        if self.catalog:
            vendor, part, reverse = self.catalog
            return replace(self, name=f"{self.name} (flipped)", catalog=(vendor, part, not reverse))
        if self.reflects or any(row.kind in ("coordinate_break", "grating") for row in self.rows):
            raise ValueError(f"{self.name}: only lenses can be flipped.")
        rows, last = self.rows, len(self.rows) - 1
        name = f"{self.name} (flipped)"
        flipped = []
        for j in range(last + 1):
            source = rows[last - j]
            inside = rows[last - 1 - j] if j < last else None  # glass after this new surface
            flipped.append(replace(
                source,
                name=f"{name} surface {j + 1}",
                radius=source.radius if math.isinf(source.radius) else -source.radius,
                coefficients=tuple(-term for term in source.coefficients),
                material=inside.material if inside else "",
                thickness=inside.thickness if inside else self.rows[-1].thickness,
            ))
        return Optic(name, tuple(flipped))


def orient_row(row: Surface, direction: int) -> Surface:
    """Convert a +Z row for a beam travelling along the local sequential -Z."""
    if direction == 1:
        return row
    if row.kind == "coordinate_break":
        return replace(row, thickness=-row.thickness, tilt_x=-row.tilt_x, tilt_y=-row.tilt_y)
    radius = row.radius if math.isinf(row.radius) else -row.radius
    return replace(row, radius=radius, thickness=-row.thickness,
                   coefficients=tuple(-term for term in row.coefficients))


def _positive(what: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{what} must be a positive number of mm, got {value!r}.")
    return float(value)


def _angle(what: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not abs(value) < 90:
        raise ValueError(f"{what} must be between -90 and 90 degrees, got {value!r}.")
    return float(value)


def _axis(axis: str) -> str:
    if axis not in ("x", "y"):
        raise ValueError(f"axis must be 'x' or 'y', got {axis!r}.")
    return axis


def _aperture(clear_radius):
    return None if clear_radius is None else CircularAperture(clear_radius)


def _radius(curvature: float) -> float:
    """.zmx files store curvature (1/R). Zero curvature means flat."""
    return INF if curvature == 0 else 1.0 / curvature


# Which coordinate-break tilt sends the beam to each local direction (light travelling +Z).
# interrupt.py flips the sign automatically when light travels -Z after a mirror.
_TURNS = {"+y": ("x", 1.0), "up": ("x", 1.0), "-y": ("x", -1.0), "down": ("x", -1.0),
          "+x": ("y", -1.0), "-x": ("y", 1.0)}


def _fold(angle, axis, turn):
    """Return (tilt axis, signed tilt). turn= ('+y', '-y', '+x', '-x') overrides axis and sign."""
    angle = _angle("fold angle", angle)
    if turn is None:
        return _axis(axis), angle
    key = str(turn).strip().lower()
    if key not in _TURNS:
        raise ValueError(f"turn must be '+y', '-y', '+x' or '-x' (or 'up', 'down'), got {turn!r}.")
    tilt_axis, sign = _TURNS[key]
    return tilt_axis, sign * abs(angle)


# ==== Lenses ===================================================================

def singlet(focal_length=None, *, r1=None, r2=None, thickness=4.0, glass="N-BK7",
            design_index=N_BK7_INDEX, clear_radius=None, name="singlet") -> Optic:
    """A single lens.

    singlet(focal_length=50)                 symmetric biconvex lens, f = 50 mm
    singlet(r1=60, r2=-60, thickness=5)      your own radii (INF = flat side)
    """
    thickness = _positive("thickness", thickness)
    if focal_length is not None:
        if r1 is not None or r2 is not None:
            raise ValueError("singlet: give focal_length OR r1 and r2, not both.")
        if focal_length <= 0:
            raise ValueError("singlet(focal_length=...) makes positive lenses. Use r1= and r2= for a negative lens.")
        radius = biconvex_lens(focal_length, thickness, glass, design_index=design_index)[0].radius
        r1, r2 = radius, -radius
    elif r1 is None or r2 is None:
        raise ValueError("singlet needs focal_length=..., or both r1=... and r2=....")
    aperture = _aperture(clear_radius)
    return Optic(name, (
        surface(r1, thickness, glass, f"{name} front", aperture=aperture),
        surface(r2, 0.0, "", f"{name} back", aperture=aperture),
    ))


def plano_convex(focal_length, *, thickness=4.0, glass="N-BK7", design_index=N_BK7_INDEX,
                 curved_side_first=True, clear_radius=None, name="plano-convex") -> Optic:
    """A plano-convex lens. Its focal length is R / (n - 1)."""
    radius = _positive("focal_length", focal_length) * (design_index - 1.0)
    first, second = (radius, INF) if curved_side_first else (INF, -radius)
    return singlet(r1=first, r2=second, thickness=thickness, glass=glass,
                   clear_radius=clear_radius, name=name)


def cemented(radii, thicknesses, glasses, *, clear_radius=None, name="cemented lens") -> Optic:
    """Any cemented lens (doublet, triplet, ...), in the order light meets the surfaces.

    N elements need N+1 radii, N thicknesses and N glasses.
    """
    radii, thicknesses, glasses = tuple(radii), tuple(thicknesses), tuple(glasses)
    if len(radii) < 2 or len(thicknesses) != len(radii) - 1 or len(glasses) != len(thicknesses):
        raise ValueError("cemented needs N+1 radii, N thicknesses and N glasses (N = number of elements).")
    aperture = _aperture(clear_radius)
    rows = [surface(r, _positive(f"thickness {i}", t), g, f"{name} surface {i}", aperture=aperture)
            for i, (r, t, g) in enumerate(zip(radii, thicknesses, glasses), start=1)]
    rows.append(surface(radii[-1], 0.0, "", f"{name} surface {len(radii)}", aperture=aperture))
    return Optic(name, tuple(rows))


def doublet(r1, r2, r3, t1, t2, glass1, glass2, *, clear_radius=None, name="doublet") -> Optic:
    """A cemented doublet. Copy radii, thicknesses and glasses from the vendor drawing."""
    return cemented((r1, r2, r3), (t1, t2), (glass1, glass2), clear_radius=clear_radius, name=name)


def asphere(r1, r2, thickness, glass="N-BK7", *, conic1=0.0, conic2=0.0, terms1=(), terms2=(),
            clear_radius=None, name="asphere") -> Optic:
    """An even-asphere singlet. terms are the r^2, r^4, r^6 ... coefficients
    (Par 1, Par 2, Par 3 ... in the Lens Data Editor)."""
    aperture = _aperture(clear_radius)
    return Optic(name, (
        Surface(name=f"{name} front", kind="even_asphere", radius=r1, conic=conic1,
                thickness=_positive("thickness", thickness), material=glass,
                coefficients=tuple(terms1), aperture=aperture),
        Surface(name=f"{name} back", kind="even_asphere", radius=r2, conic=conic2,
                coefficients=tuple(terms2), aperture=aperture),
    ))


def window(thickness, glass="N-BK7", *, clear_radius=None, name="window") -> Optic:
    """A flat glass plate, e.g. a filter or a cover glass."""
    return singlet(r1=INF, r2=INF, thickness=thickness, glass=glass, clear_radius=clear_radius, name=name)


def ideal_lens(focal_length, *, name="ideal lens") -> Optic:
    """A perfect thin lens with no aberrations. Handy for quick what-if checks."""
    return Optic(name, (Surface(name=name, kind="paraxial", focal_length=focal_length),))


def marker(name="marker") -> Optic:
    """An empty flat plane, e.g. to label an intermediate image."""
    return Optic(name, (surface(name=name),))


def group(*parts, name="lens group") -> Optic:
    """Chain lenses with air gaps in mm: group(lens_a, 50, lens_b, 10, lens_c)."""
    rows, expect_optic = [], True
    for part in parts:
        if expect_optic:
            if not isinstance(part, Optic):
                raise ValueError("group() alternates optics and gaps, e.g. group(lens_a, 50, lens_b).")
            if part.catalog:
                raise ValueError("catalog lenses can't go inside group() yet. Give each its own place(...) line.")
            if part.reflects:
                raise ValueError("group() is for lenses. Place mirrors and prisms with their own place(...) line.")
            rows.extend(part.rows)
        else:
            if isinstance(part, bool) or not isinstance(part, (int, float)) or part < 0:
                raise ValueError(f"Gaps in group() must be 0 or more mm, got {part!r}.")
            rows[-1] = replace(rows[-1], thickness=float(part))
        expect_optic = not expect_optic
    if not rows or expect_optic:
        raise ValueError("group() must start and end with an optic, e.g. group(lens_a, 50, lens_b).")
    return Optic(name, tuple(rows))


# ==== Mirrors, prisms and gratings ============================================

def mirror(radius=INF, *, conic=0.0, fold_angle=0.0, axis="x", turn=None, clear_radius=None,
           name="mirror") -> Optic:
    """A reflecting surface.

    fold_angle=0              light goes straight back
    fold_angle=45, turn="+y"  tilted 45 degrees, the beam turns 90 degrees towards local +Y
    radius=-200               a concave mirror with a 200 mm radius (INF = flat)
    """
    axis, fold_angle = _fold(fold_angle, axis, turn)
    reflector = surface(radius, 0.0, "MIRROR", name, conic, aperture=_aperture(clear_radius))
    pose = MirrorPose(axis, fold_angle)
    optic = Optic(name, (reflector,), reflects=True, mirror_pose=pose)
    return optic.with_mirror_pose(pose) if fold_angle else optic


def fold_mirror(angle=45.0, *, turn=None, axis="x", clear_radius=None, name="fold mirror") -> Optic:
    """A flat mirror tilted by `angle`. The beam turns by twice that (45 -> 90 degrees).

    fold_mirror(turn="+y")   turn towards local +Y   ("-y", "+x", "-x" also work)
    fold_mirror(30)          the old style: a signed tilt about local X
    """
    return mirror(INF, fold_angle=angle, axis=axis, turn=turn, clear_radius=clear_radius, name=name)


def scan_mirror(scan_angle=0.0, *, fold_angle=45.0, turn=None, axis="x", clear_radius=None,
                name="scan mirror") -> Optic:
    """A galvo / scanning mirror (pattern from Scanning mirror.zmx).

    scan_angle is the mechanical rotation away from the nominal fold.
    The beam moves by twice the scan angle.
    """
    axis, fold = _fold(fold_angle, axis, turn)
    pose = MirrorPose(axis, fold, _angle("scan angle", scan_angle))
    reflector = surface(INF, 0.0, "MIRROR", name, aperture=_aperture(clear_radius))
    return Optic(name, (reflector,), reflects=True).with_mirror_pose(pose)


# ==== Stock lenses from OpticStudio's vendor catalogues ========================

def catalog_lens(vendor, part, *, flipped=False, name=None) -> Optic:
    """A stock lens from OpticStudio's Lens Catalogs (Libraries > Lens Catalogs).

    catalog_lens("THORLABS", "LA1050")   vendor and part number exactly as the catalogue shows them
    Not sure of the part number? Set SEARCH_CATALOG in my_interrupt.py to list them.
    """
    vendor, part = str(vendor).strip(), str(part).strip()
    if not vendor or not part:
        raise ValueError("catalog_lens needs a vendor and a part number, e.g. catalog_lens('THORLABS', 'LA1050').")
    return Optic(name or f"{vendor} {part}", (), catalog=(vendor, part, bool(flipped)))


def thorlabs(part, *, flipped=False) -> Optic:
    """A Thorlabs stock lens, e.g. thorlabs("LA1050") or thorlabs("AC254-050-A")."""
    return catalog_lens("THORLABS", part, flipped=flipped)


def edmund(part, *, flipped=False) -> Optic:
    """An Edmund Optics stock lens, using the part number shown in OpticStudio's catalogue."""
    return catalog_lens("EDMUND OPTICS", part, flipped=flipped)


def right_angle_prism(face=100.0, glass="N-BK7", *, angle=45.0, axis="x", name="right-angle prism") -> Optic:
    """A right-angle prism used as a 90 degree fold (from Prisms using coordinate breaks.ZMX).

    Light enters one face, reflects off the hypotenuse (TIR, modelled as a mirror)
    and leaves through the other face. It travels face/2 in glass each way.
    """
    half = _positive("face", face) / 2
    tilt = {f"tilt_{_axis(axis)}": _angle("angle", angle)}
    return Optic(name, (
        surface(INF, half, glass, f"{name} entrance face"),
        coordinate_break(name=f"{name} tilt in", **tilt),
        surface(INF, 0.0, "MIRROR", f"{name} hypotenuse"),
        coordinate_break(name=f"{name} tilt out", thickness=-half, **tilt),  # still inside the glass
        surface(INF, 0.0, "", f"{name} exit face"),
    ), reflects=True)


def grating(lines_per_mm=200.0, *, order=1, tilt=10.0, axis="x", reflective=False, name="grating") -> Optic:
    """A ruled diffraction grating (from Grating.zmx: 200 lines/mm, order 1, tilted 10 degrees)."""
    grooves = Surface(name=name, kind="grating", lines_per_um=_positive("lines_per_mm", lines_per_mm) / 1000,
                      order=order, material="MIRROR" if reflective else "")
    tilt, key = _angle("tilt", tilt), f"tilt_{_axis(axis)}"
    if tilt == 0:
        return Optic(name, (grooves,), reflects=reflective)
    tilt_out = tilt if reflective else -tilt
    return Optic(name, (
        coordinate_break(name=f"{name} tilt in", **{key: tilt}),
        grooves,
        coordinate_break(name=f"{name} tilt out", **{key: tilt_out}),
    ), reflects=reflective)


# ==== Lenses copied from the OpticStudio sample files ==========================

def even_asphere_lens(glass="N-BK7", *, name="even asphere lens") -> Optic:
    """Even Asphere.zmx: 10 mm thick asphere, about 52.5 mm back focus, 20 mm beam.
    (The sample uses the older glass BK7. N-BK7 is almost identical.)"""
    return asphere(_radius(2.078511033623e-02), _radius(-1.446340140581e-02), 10.0, glass,
                   terms1=(0.0, -1.50709699686e-05), terms2=(0.0, -1.269052175725e-05),
                   clear_radius=15.0, name=name)


def apochromat_triplet(*, name="apochromat") -> Optic:
    """Apochromat.zmx: three-glass cemented apochromat, about 97.8 mm back focus, 10 mm beam."""
    radii = (_radius(1.256576423519903396e-02), _radius(4.245521118644735026e-02),
             _radius(4.346522392872248508e-02), _radius(-1.309670600144144381e-02))
    return cemented(radii, (1.0, 1.0, 2.0), ("N-KZFS2", "N-SF66", "N-FK51A"), clear_radius=6.0, name=name)


def relay_doublet(*, name="relay doublet") -> Optic:
    """One achromatic doublet from Relay lens.zmx (SK11 + SF19), 15 mm clear radius."""
    radii = (_radius(3.28612171208e-03), _radius(-1.204340478086e-02), _radius(-5.010173686029e-03))
    return cemented(radii, (7.0, 3.0), ("SK11", "SF19"), clear_radius=15.0, name=name)


def relay_1to1(*, name="1:1 relay") -> Optic:
    """Relay lens.zmx: two doublets back to back, 50 mm apart. The sample images
    an object 250 mm before the first lens onto a plane 250 mm after the last."""
    return group(relay_doublet(name="relay doublet 1"), 50.0,
                 relay_doublet(name="relay doublet 2").flipped(), name=name)


def scan_lens(*, name="scan lens") -> Optic:
    """The SF1 meniscus from Scanning mirror.zmx. There it sits 20 mm after the
    scan mirror and focuses about 150 mm away."""
    return singlet(r1=-_radius(1.633981379999999844e-02), r2=-_radius(2.432322428299999936e-02),
                   thickness=7.0, glass="SF1", clear_radius=20.0, name=name)
