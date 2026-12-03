
"""Native ray checks, batch real-ray traces, and layout windows."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Mapping, Sequence

if TYPE_CHECKING:
    from system_design.session import ZemaxSession

LAYOUT_KINDS = {"2d": "Draw2D", "3d": "Draw3D", "shaded": "ShadedModel"}


def _primary_wavelength(z: "ZemaxSession") -> int:
    wv = z.system_data.Wavelengths
    for i in range(1, int(wv.NumberOfWavelengths) + 1):
        if bool(wv.GetWavelength(i).IsPrimary):
            return i
    return 1


def _normalized_fields(z: "ZemaxSession") -> list[tuple[int, float, float, float, float]]:
    """(number, x, y, Hx, Hy) for every field, using the system's normalization."""
    f = z.system_data.Fields
    points = [(float(f.GetField(i).X), float(f.GetField(i).Y))
              for i in range(1, int(f.NumberOfFields) + 1)]

    rectangular = "rect" in str(getattr(f, "Normalization", "Radial")).lower()
    if rectangular:
        max_x = max(abs(x) for x, _ in points) or 1.0
        max_y = max(abs(y) for _, y in points) or 1.0
        scale = lambda x, y: (x / max_x, y / max_y)
    else:
        r_max = max(math.hypot(x, y) for x, y in points) or 1.0
        scale = lambda x, y: (x / r_max, y / r_max)

    return [(i, x, y, *scale(x, y)) for i, (x, y) in enumerate(points, start=1)]


def _ray(z: "ZemaxSession", operand: str, surface: int, wave: int,
         hx: float, hy: float, px: float, py: float) -> float:
    """Evaluate a single real-ray merit operand (e.g. REAX, REAY) without editing the MFE."""
    import zospy as zp

    op = getattr(zp.constants.Editors.MFE.MeritOperandType, operand)
    return float(z.mfe.GetOperandValue(op, int(surface), int(wave),
                                       float(hx), float(hy), float(px), float(py), 0.0, 0.0))


def chief_ray_table(z: "ZemaxSession", planes: Mapping[str, int],
                    wave: int | None = None) -> list[dict]:
    """For every field, trace real rays to each named surface.

    chief_x / chief_y : chief-ray position (mm) on that surface
    beam_y            : distance between the top and bottom marginal rays (mm)
                        (~0 means the beam is focused there)
    """
    n_waves = int(z.system_data.Wavelengths.NumberOfWavelengths)
    wave = _primary_wavelength(z) if wave is None else int(wave)
    if not 1 <= wave <= n_waves:
        raise ValueError(f"wave must be between 1 and {n_waves}, got {wave}")

    n_surfaces = int(z.lde.NumberOfSurfaces)
    for name, s in planes.items():
        if not 0 < int(s) < n_surfaces:
            raise ValueError(f"Surface for {name!r} must be between 1 and {n_surfaces - 1}, got {s}")

    rows = []
    for number, x, y, hx, hy in _normalized_fields(z):
        row = {"field": number, "field_x": x, "field_y": y}
        for name, s in planes.items():
            row[f"chief_x@{name}"] = _ray(z, "REAX", s, wave, hx, hy, 0.0, 0.0)
            row[f"chief_y@{name}"] = _ray(z, "REAY", s, wave, hx, hy, 0.0, 0.0)
            top = _ray(z, "REAY", s, wave, hx, hy, 0.0, 1.0)
            bottom = _ray(z, "REAY", s, wave, hx, hy, 0.0, -1.0)
            row[f"beam_y@{name}"] = abs(top - bottom)
        rows.append(row)
    return rows


def open_layout(z: "ZemaxSession", kind: str = "2d"):
    """Open a layout window in OpticStudio ("2d", "3d" or "shaded")."""
    key = str(kind).strip().lower()
    if key not in LAYOUT_KINDS:
        raise ValueError(f"kind must be one of {list(LAYOUT_KINDS)}, got {kind!r}")
    import zospy as zp

    idm = getattr(zp.constants.Analysis.AnalysisIDM, LAYOUT_KINDS[key])
    analysis = z._require_oss().Analyses.New_Analysis(idm)
    analysis.ApplyAndWaitForCompletion()
    return analysis


# ---- Batch ray tracing with explicit failure and vignette status -----------


@dataclass(frozen=True)
class TracedRay:
    error_code: int
    vignetted_at: int
    x: float
    y: float
    l: float
    m: float
    n: float

    @property
    def valid(self) -> bool:
        return (self.error_code == 0 and self.vignetted_at == 0
                and all(math.isfinite(value) for value in (self.x, self.y, self.l, self.m, self.n)))


def trace_normalized_rays(
    session: ZemaxSession,
    surface: int,
    pupil_points: Sequence[tuple[float, float]],
    wavelength: int,
    *,
    field: tuple[float, float] = (0.0, 0.0),
) -> list[TracedRay]:
    """Trace an ordered list of normalized pupil coordinates to one surface.

    Positions and direction cosines are in that surface's local frame.
    Failed and vignetted rays are returned with their status codes.
    """
    import zospy as zp

    if not pupil_points:
        raise ValueError("Provide at least one normalized pupil point.")
    tool = session.tools.OpenBatchRayTrace()
    if tool is None:
        raise RuntimeError("Could not open Batch Ray Trace. Close any tools open in OpticStudio.")
    try:
        constants = zp.constants.Tools.RayTrace
        data = tool.CreateNormUnpol(len(pupil_points), constants.RaysType.Real, surface)
        if data is None:
            raise RuntimeError(f"Could not start a normalized real-ray trace to surface {surface}.")
        for px, py in pupil_points:
            if not data.AddRay(wavelength, *field, px, py, constants.OPDMode.None_):
                raise RuntimeError(f"OpticStudio rejected the pupil point ({px}, {py}).")

        tool.RunAndWaitForCompletion()
        if not data.StartReadingResults():
            raise RuntimeError(f"No ray results were returned at surface {surface}.")
        rays = []
        for expected in range(1, len(pupil_points) + 1):
            ok, number, error, vignette, x, y, _z, l, m, n, *_rest = data.ReadNextResult()
            if not ok or number != expected:
                raise RuntimeError(f"Missing or out-of-order ray {expected} at surface {surface}.")
            rays.append(TracedRay(int(error), int(vignette), float(x), float(y),
                                  float(l), float(m), float(n)))
        return rays
    finally:
        tool.Close()
