"""Surface recipes and first-order optical helpers for sequential prescriptions."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

from system_design.settings import _items, _num, _text

INF = math.inf  # flat radius or object at infinity
AIR = ""  # empty material means air
SURFACE_KINDS = ("standard", "paraxial", "coordinate_break", "even_asphere", "grating")


@dataclass(frozen=True)
class CircularAperture:
    """Clear circular aperture in a surface's local XY plane, in millimetres."""

    radius: float
    decenter_x: float = 0.0
    decenter_y: float = 0.0

    def __post_init__(self):
        object.__setattr__(self, "radius", _num("aperture radius", self.radius, positive=True))
        for name in ("decenter_x", "decenter_y"):
            object.__setattr__(self, name, _num(f"aperture {name}", getattr(self, name)))


@dataclass(frozen=True)
class Surface:
    """One row in a sequential prescription."""

    name: str = ""
    radius: float = INF
    thickness: float = 0.0          # distance to the NEXT surface
    material: str = AIR
    conic: float = 0.0
    semi_diameter: float | None = None   # None = automatic
    is_stop: bool = False
    kind: str = "standard"          # "standard", "paraxial", "coordinate_break"
    focal_length: float | None = None    # paraxial only
    decenter_x: float = 0.0         # coordinate break only
    decenter_y: float = 0.0
    tilt_x: float = 0.0
    tilt_y: float = 0.0
    tilt_z: float = 0.0
    aperture: CircularAperture | None = None
    coefficients: tuple[float, ...] = ()  # even_asphere only: r^2, r^4, r^6 ... terms
    lines_per_um: float = 0.0             # grating only
    order: float = 1.0                    # grating only (diffraction order)

    def __post_init__(self):
        if self.kind not in SURFACE_KINDS:
            raise ValueError(f"Unknown surface kind {self.kind!r}. Choose from {SURFACE_KINDS}.")
        if not isinstance(self.is_stop, bool):
            raise ValueError("is_stop must be True or False")
        object.__setattr__(self, "name", _text("name", self.name))
        object.__setattr__(self, "material", _text("material", self.material))
        object.__setattr__(self, "radius", _num("radius", self.radius, nonzero=True, allow_inf=True))
        object.__setattr__(self, "thickness", _num("thickness", self.thickness))
        object.__setattr__(self, "conic", _num("conic", self.conic))
        if self.semi_diameter is not None:
            diameter = _num("semi_diameter", self.semi_diameter, positive=True)
            object.__setattr__(self, "semi_diameter", diameter)
        if self.aperture is not None:
            if not isinstance(self.aperture, CircularAperture):
                raise ValueError("aperture must be a CircularAperture")
            if self.kind == "coordinate_break":
                raise ValueError("Set the aperture on the optical surface after the coordinate break")
        if self.kind == "paraxial":
            focal_length = _num("focal_length", self.focal_length, nonzero=True)
            object.__setattr__(self, "focal_length", focal_length)
        if self.kind == "coordinate_break":
            for parameter in ("decenter_x", "decenter_y", "tilt_x", "tilt_y", "tilt_z"):
                object.__setattr__(self, parameter, _num(parameter, getattr(self, parameter)))
        if self.kind == "even_asphere":
            terms = tuple(_num(f"asphere term {i}", value)
                          for i, value in enumerate(_items("coefficients", self.coefficients), start=1))
            if len(terms) > 8:
                raise ValueError("An even asphere takes at most 8 terms (r^2 up to r^16).")
            object.__setattr__(self, "coefficients", terms)
        elif self.coefficients:
            raise ValueError("coefficients are only used by even_asphere surfaces.")
        if self.kind == "grating":
            object.__setattr__(self, "lines_per_um", _num("lines_per_um", self.lines_per_um, positive=True))
            object.__setattr__(self, "order", _num("order", self.order))


# =============================================================================
#  Building blocks  (these are what you use in your design files)
# =============================================================================
def surface(radius=INF, thickness=0.0, material=AIR, name="", conic=0.0,
            semi_diameter=None, *, aperture: CircularAperture | None = None) -> Surface:
    """One general surface (one row of the Lens Data Editor)."""
    return Surface(name=name, radius=radius, thickness=thickness, material=material,
                   conic=conic, semi_diameter=semi_diameter, aperture=aperture)


def stop(thickness=0.0, name="stop", semi_diameter=None) -> Surface:
    """Mark a surface as the system aperture stop."""
    return Surface(thickness=thickness, name=name, semi_diameter=semi_diameter, is_stop=True)


def dummy(thickness=0.0, name="") -> Surface:
    """A flat air surface: a marker plane (e.g. an intermediate image) or a spacer."""
    return surface(thickness=thickness, name=name)


def lens(r1, r2, center_thickness, material="N-BK7", air_after=0.0, name="lens",
         conic1=0.0, conic2=0.0, semi_diameter=None) -> list[Surface]:
    """A singlet lens = 2 surfaces (front + back)."""
    material = _text("material", material)
    if not material:
        raise ValueError(f"{name}: a lens needs a glass material, e.g. \"N-BK7\"")
    return [
        surface(r1, center_thickness, material, f"{name} front", conic1, semi_diameter),
        surface(r2, air_after, AIR, f"{name} back", conic2, semi_diameter),
    ]


def biconvex_focal_distance(focal_length, center_thickness=3.0, design_index=1.5168) -> float:
    """Distance from the lens vertex to its focal point, for biconvex_lens()."""
    return _equi_biconvex(focal_length, center_thickness, design_index)[1]


def biconvex_lens(focal_length, center_thickness=3.0, material="N-BK7", air_after=None,
                  design_index=1.5168, name="lens") -> list[Surface]:
    """A symmetric biconvex lens with the focal length you ask for.

    air_after=None -> distance to its back focal point (focus / collimation plane).
    design_index   -> refractive index used for the radii (1.5168 = N-BK7 at 587.6 nm).
    """
    radius, bfd = _equi_biconvex(focal_length, center_thickness, design_index)
    gap = bfd if air_after is None else air_after
    return lens(radius, -radius, center_thickness, material, gap,
                f"{name} (f={float(focal_length):g})")


def ideal_lens(focal_length, air_after=None, name="ideal lens") -> Surface:
    """A perfect thin lens (paraxial surface). No aberrations, drawn as a line.

    air_after=None -> one focal length.
    """
    f = _num("focal_length", focal_length, nonzero=True)
    gap = f if air_after is None else _num("air_after", air_after)
    return Surface(name=name, thickness=gap,
                   kind="paraxial", focal_length=f)


def mirror(radius=INF, thickness=0.0, name="mirror") -> Surface:
    """A reflecting surface. Choose the following thickness in the local frame."""
    return surface(radius=radius, thickness=thickness, material="MIRROR", name=name)


def coordinate_break(tilt_x=0.0, tilt_y=0.0, tilt_z=0.0, decenter_x=0.0, decenter_y=0.0,
                     thickness=0.0, name="") -> Surface:
    """Tilt/decenter everything that follows (degrees / mm). Advanced: used for fold mirrors."""
    return Surface(
        name=name, thickness=thickness, kind="coordinate_break",
        tilt_x=tilt_x, tilt_y=tilt_y, tilt_z=tilt_z,
        decenter_x=decenter_x, decenter_y=decenter_y,
    )


def galvo_angles(angles_deg: Sequence, mechanical: bool = False, axis: str = "y") -> list[tuple]:
    """Turn galvo scan angles into fields (use with field_type="angle").

    mechanical=True -> the angles are mirror rotations; the beam deflects 2x.
    """
    axis = str(axis).strip().lower()
    if axis not in ("x", "y"):
        raise ValueError(f"axis must be \"x\" or \"y\", got {axis!r}")
    factor = 2.0 if mechanical else 1.0
    out = []
    for a in _items("galvo angles", angles_deg):
        optical = factor * _num("galvo angle", a)
        out.append((optical, 0.0, 1.0) if axis == "x" else (0.0, optical, 1.0))
    return out


def _equi_biconvex(focal_length, thickness, index) -> tuple[float, float]:
    """Radius R (front +R, back -R) and back focal distance of a thick equi-biconvex lens."""
    f = _num("focal_length", focal_length, positive=True)
    t = _num("center_thickness", thickness, positive=True)
    n = _num("design_index", index)
    if n <= 1.0:
        raise ValueError(f"design_index must be > 1, got {n}")
    if t >= n * f:
        raise ValueError(f"center_thickness {t} is too large for f = {f} (must be < {n * f:.2f})")
    radius = f * (n - 1.0) * (1.0 + math.sqrt(1.0 - t / (n * f)))
    bfd = f * (1.0 - (n - 1.0) * t / (n * radius))
    return radius, bfd
