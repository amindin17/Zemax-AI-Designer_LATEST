"""Read native sequential surface geometry without changing the lens."""

from __future__ import annotations

import math
from dataclasses import dataclass

MM_PER_UNIT = {"millimeters": 1.0, "centimeters": 10.0, "inches": 25.4, "meters": 1000.0}


def lens_scale(system_data) -> float:
    units = str(system_data.Units.LensUnits).casefold()
    if units not in MM_PER_UNIT:
        raise ValueError(f"Unknown lens units: {units}.")
    return MM_PER_UNIT[units]


def finite_number(value, scale: float = 1.0) -> float | None:
    """Convert a native length or number, carrying unavailable values as None."""
    if value is None:
        return None
    number = float(value) * scale
    return number if math.isfinite(number) else None


@dataclass(frozen=True)
class SurfaceFrame:
    origin: tuple[float, float, float]
    rotation: tuple[float, ...]  # 3×3 local-to-global matrix, row-major

    @property
    def axis(self) -> tuple[float, float, float]:
        return self.rotation[2], self.rotation[5], self.rotation[8]


def surface_frame(lde, surface: int, scale: float = 1.0) -> SurfaceFrame | None:
    """Read the vertex and local frame in OpticStudio's global coordinates."""
    try:
        ok, *matrix = lde.GetGlobalMatrix(surface)
    except TypeError:
        # Older Python.NET bindings need the out-parameter placeholders.
        ok, *matrix = lde.GetGlobalMatrix(surface, *([0.0] * 12))
    if not ok or len(matrix) != 12 or not all(math.isfinite(value) for value in matrix):
        return None
    return SurfaceFrame(tuple(float(value) * scale for value in matrix[9:]),
                        tuple(float(value) for value in matrix[:9]))


APERTURE_SHAPES = {
    "CircularAperture": "circle",
    "CircularObscuration": "circle",
    "RectangularAperture": "rectangle",
    "RectangularObscuration": "rectangle",
    "EllipticalAperture": "ellipse",
    "EllipticalObscuration": "ellipse",
}


def aperture_outline(row, scale: float = 1.0) -> dict:
    """Read geometry for common apertures in surface-local millimetres."""
    data = getattr(row, "ApertureData", None)
    kind = str(data.CurrentType) if data is not None else "None"
    outline = dict(aperture_type=kind, shape=None, outline_source=None, center_x_mm=None, center_y_mm=None,
                   half_width_x_mm=None, half_width_y_mm=None, inner_radius_mm=None)
    if kind in ("None", "None_", "FloatingAperture"):
        radius = finite_number(row.SemiDiameter, scale)
        if radius is not None and radius > 0:
            outline.update(outline_source="clear semi-diameter", shape="circle", center_x_mm=0.0,
                           center_y_mm=0.0, half_width_x_mm=radius, half_width_y_mm=radius)
        return outline
    shape = APERTURE_SHAPES.get(kind)
    if shape is None:
        return outline

    settings = getattr(data.CurrentTypeSettings, f"_S_{kind}")
    if shape == "circle":
        x = y = finite_number(settings.MaximumRadius, scale)
        inner = finite_number(settings.MinimumRadius, scale)
    else:
        x = finite_number(settings.XHalfWidth, scale)
        y = finite_number(settings.YHalfWidth, scale)
        inner = None
    outline.update(outline_source="surface aperture", shape=shape, center_x_mm=finite_number(settings.ApertureXDecenter, scale),
                   center_y_mm=finite_number(settings.ApertureYDecenter, scale),
                   half_width_x_mm=x, half_width_y_mm=y, inner_radius_mm=inner)
    return outline
