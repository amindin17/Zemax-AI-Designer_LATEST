"""Public sequential design API and Lens Data Editor build workflow."""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass

from system_design.analysis import chief_ray_table, open_layout
from system_design.design import Design, Prescription, prepare_prescription, validate
from system_design.session import ZemaxSession
from system_design.settings import aperture_summary, apply_system_settings, fields_table, wavelengths_table
from system_design.surfaces import (
    AIR,
    INF,
    CircularAperture,
    Surface,
    biconvex_focal_distance,
    biconvex_lens,
    coordinate_break,
    dummy,
    galvo_angles,
    ideal_lens,
    lens,
    mirror,
    stop,
    surface,
)

__all__ = [
    "AIR", "INF", "Design", "Surface", "run", "validate", "build_design",
    "BuildError", "BuildResult", "CircularAperture", "surface", "stop",
    "dummy", "lens", "biconvex_lens", "biconvex_focal_distance", "ideal_lens",
    "mirror", "coordinate_break", "galvo_angles",
]


# ---- Lens Data Editor ------------------------------------------------------


def _set_stop(lde, index: int) -> None:
    row = lde.GetSurfaceAt(index)
    try:
        row.IsStop = True
    except Exception:
        # Compatibility with ZOS-API versions that expose a writable editor property.
        lde.StopSurface = index
    if not bool(row.IsStop):
        raise RuntimeError(f"OpticStudio did not accept surface {index} as the stop.")


def _change_type(row, surface_type) -> None:
    if not row.ChangeType(row.GetSurfaceTypeSettings(surface_type)):
        raise RuntimeError(f"OpticStudio could not set surface type to {surface_type}.")


def _write_aperture(row, aperture: CircularAperture, constants) -> None:
    data = row.ApertureData
    settings = data.CreateApertureTypeSettings(constants.SurfaceApertureTypes.CircularAperture)
    circle = settings._S_CircularAperture
    circle.MinimumRadius = 0.0
    circle.MaximumRadius = aperture.radius
    circle.ApertureXDecenter = aperture.decenter_x
    circle.ApertureYDecenter = aperture.decenter_y
    if not data.ChangeApertureTypeSettings(settings):
        raise RuntimeError("OpticStudio rejected the circular aperture.")


def _write_surface(row, surface: Surface, constants) -> None:
    if surface.kind in ("standard", "even_asphere"):
        if surface.kind == "even_asphere":
            _change_type(row, constants.SurfaceType.EvenAspheric)
            for number, term in enumerate(surface.coefficients, start=1):
                row.GetSurfaceCell(getattr(constants.SurfaceColumn, f"Par{number}")).DoubleValue = term
        if math.isfinite(surface.radius):  # New surfaces are already flat.
            row.Radius = surface.radius
        row.Conic = surface.conic
        row.Material = surface.material
    elif surface.kind == "paraxial":
        _change_type(row, constants.SurfaceType.Paraxial)
        row.GetSurfaceCell(constants.SurfaceColumn.Par1).DoubleValue = surface.focal_length
    elif surface.kind == "grating":
        _change_type(row, constants.SurfaceType.DiffractionGrating)
        row.GetSurfaceCell(constants.SurfaceColumn.Par1).DoubleValue = surface.lines_per_um
        row.GetSurfaceCell(constants.SurfaceColumn.Par2).DoubleValue = surface.order
        row.Material = surface.material
    elif surface.kind == "coordinate_break":
        _change_type(row, constants.SurfaceType.CoordinateBreak)
        parameters = (
            ("Par1", surface.decenter_x),
            ("Par2", surface.decenter_y),
            ("Par3", surface.tilt_x),
            ("Par4", surface.tilt_y),
            ("Par5", surface.tilt_z),
        )
        for column, value in parameters:
            row.GetSurfaceCell(getattr(constants.SurfaceColumn, column)).DoubleValue = value
    else:
        raise ValueError(f"No Lens Data Editor writer for surface kind {surface.kind!r}.")

    row.Thickness = surface.thickness
    row.Comment = surface.name
    if surface.semi_diameter is not None:
        row.SemiDiameter = surface.semi_diameter
    if surface.aperture is not None:
        _write_aperture(row, surface.aperture, constants)


def write_prescription(z: ZemaxSession, prescription: Prescription) -> None:
    import zospy as zp

    z.new()
    z.system_data.Units.LensUnits = zp.constants.SystemData.ZemaxSystemUnits.Millimeters
    lde = z.lde
    for _ in range(len(prescription.rows) - 1):
        if lde.InsertNewSurfaceAt(int(lde.NumberOfSurfaces) - 1) is None:
            raise RuntimeError("OpticStudio could not insert a Lens Data Editor row.")

    if math.isfinite(prescription.object_distance):
        lde.GetSurfaceAt(0).Thickness = prescription.object_distance

    _set_stop(lde, prescription.stop_index)
    for index, surface in enumerate(prescription.rows, start=1):
        try:
            _write_surface(lde.GetSurfaceAt(index), surface, zp.constants.Editors.LDE)
        except Exception as exc:
            raise RuntimeError(f"Surface {index} ({surface.name!r}): {exc}") from exc

    lde.GetSurfaceAt(len(prescription.rows) + 1).Comment = prescription.image_name


def build_system(z: ZemaxSession, design: Design, notes: list[str]) -> dict[str, int]:
    """Build the surface prescription in an existing connection and return surface indices."""
    prescription = prepare_prescription(design)
    write_prescription(z, prescription)
    notes.extend(prescription.notes)
    return prescription.names


# ---- Build and report ------------------------------------------------------


class BuildError(RuntimeError):
    """An OpticStudio build could not complete."""


@dataclass
class BuildResult:
    """Plain Python values that remain usable after OpticStudio disconnects."""

    title: str
    surfaces: list[dict]
    aperture: dict
    fields: list[dict]
    wavelengths: list[dict]
    ray_planes: dict[str, int]
    chief_rays: list[dict]
    saved_to: str | None
    notes: list[str]
    errors: list[str]


def build_design(design: Design, mode: str = "extension") -> BuildResult:
    """Validate, build and read back a design. Raises ValueError for invalid inputs.

    A failed connection or prescription write raises BuildError. A failed save
    or chief-ray check is recorded in the result so callers can use the other data.
    """
    checked = validate(design)
    notes = list(checked.prescription.notes)
    errors = []
    saved_to = None
    rays = []

    stage = "connect to OpticStudio"
    try:
        with ZemaxSession(mode) as z:
            stage = "write the Lens Data Editor"
            write_prescription(z, checked.prescription)

            stage = "set the title, aperture, fields and wavelengths"
            apply_system_settings(z, checked)

            stage = "read back the system settings"
            surfaces = z.surface_table()
            aperture = aperture_summary(z)
            fields = fields_table(z)
            wavelengths = wavelengths_table(z)

            if checked.save_path is not None:
                try:
                    z.save(checked.save_path)
                    saved_to = str(checked.save_path)
                except Exception as exc:
                    errors.append(f"Could not save {checked.save_path}: {exc}")

            if checked.ray_planes:
                try:
                    rays = chief_ray_table(z, checked.ray_planes)
                except Exception as exc:
                    errors.append(f"Could not check chief rays: {exc}")

            if checked.layout and z.mode == "standalone":
                notes.append("Layout windows are available in Interactive Extension mode.")
            elif checked.layout:
                try:
                    open_layout(z, checked.layout)
                except Exception as exc:
                    notes.append(f"Could not open the layout window: {exc}")

            stage = "disconnect from OpticStudio"
    except Exception as exc:
        saved = f" Lens saved to {saved_to}." if saved_to else ""
        raise BuildError(f"Could not {stage}. {exc}{saved}") from exc

    return BuildResult(
        title=checked.title,
        surfaces=surfaces,
        aperture=aperture,
        fields=fields,
        wavelengths=wavelengths,
        ray_planes=checked.ray_planes,
        chief_rays=rays,
        saved_to=saved_to,
        notes=notes,
        errors=errors,
    )


def run(design: Design, mode: str = "extension", *, debug: bool = False) -> int:
    """Build a design, print its report, and return a process exit code."""
    try:
        result = build_design(design, mode)
    except (ValueError, BuildError, OSError) as exc:
        if debug:
            raise
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    _print_report(result)
    return int(bool(result.errors))


def _print_report(result: BuildResult) -> None:
    import pandas as pd

    with pd.option_context("display.width", 250, "display.max_columns", None,
                           "display.float_format", "{:.4f}".format):
        print(f"=== {result.title} ===\n")
        print("--- Surfaces ---")
        print(pd.DataFrame(result.surfaces).set_index("surface").to_string())
        print("\n--- Aperture ---")
        for key, value in result.aperture.items():
            print(f"{key:>15}: {value}")
        print("\n--- Fields ---")
        print(pd.DataFrame(result.fields).set_index("number").to_string())
        print("\n--- Wavelengths ---")
        print(pd.DataFrame(result.wavelengths).set_index("number").to_string())
        if result.chief_rays:
            print("\n--- Ray check (mm, primary wavelength) ---")
            print("planes: " + ", ".join(f"{name} = surface {index}"
                                         for name, index in result.ray_planes.items()))
            print(pd.DataFrame(result.chief_rays).set_index("field").to_string())

    for note in result.notes:
        print(f"\nNote: {note}")
    if result.saved_to is not None:
        print(f"\nSaved to: {result.saved_to}")
    for error in result.errors:
        print(f"\nError: {error}", file=sys.stderr)
    if not result.errors:
        print("\nDone.")
