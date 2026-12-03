"""Sequential image-quality measurements and native diffraction exports."""

from __future__ import annotations

import csv
import math
from pathlib import Path

from system_design.analysis import (
    TracedRay,
    _normalized_fields,
    _primary_wavelength,
    _ray,
    trace_normalized_rays,
)
from system_design.configurations import (
    is_coordinate_break,
    preserve_configuration,
    read_mirror_pose,
    select_configuration,
)
from system_design.geometry import lens_scale
from system_design.session import ZemaxSession, find_surface

CASE_COLUMNS = ("configuration", "field", "wavelength")


def case_key(row: dict) -> tuple[int, int, int]:
    return row["configuration"], row["field"], row["wavelength"]


def pupil_grid(samples_across: int) -> list[tuple[float, float]]:
    """Equal-weight points on a square grid clipped to the unit pupil."""
    if samples_across < 3 or samples_across % 2 == 0:
        raise ValueError("Use an odd pupil grid size of at least 3.")
    half = samples_across // 2
    return [(0.0, 0.0)] + [
        (x / half, y / half)
        for x in range(-half, half + 1)
        for y in range(-half, half + 1)
        if 0 < x*x + y*y <= half*half
    ]


def spot_statistics(rays: list[TracedRay], mm_per_unit: float) -> dict:
    """Calculate a geometric RMS radius about the valid-ray centroid."""
    valid = [ray for ray in rays if ray.valid]
    clipped_at = [ray.vignetted_at for ray in rays if ray.error_code == 0 and ray.vignetted_at != 0]
    rms = cx = cy = None
    if valid:
        cx = math.fsum(ray.x for ray in valid) / len(valid)
        cy = math.fsum(ray.y for ray in valid) / len(valid)
        variance = math.fsum((ray.x - cx)**2 + (ray.y - cy)**2 for ray in valid) / len(valid)
        rms = math.sqrt(variance) * mm_per_unit * 1000.0
    return {
        "spot_rms_um": rms,
        "centroid_x_mm": None if cx is None else cx * mm_per_unit,
        "centroid_y_mm": None if cy is None else cy * mm_per_unit,
        "valid_rays": len(valid),
        "vignetted_rays": len(clipped_at),
        "first_vignetted_surface": min(clipped_at, default=None),
        "failed_rays": len(rays) - len(valid) - len(clipped_at),
        "pupil_pass_fraction": len(valid) / len(rays),
    }


def chief_path(session: ZemaxSession, first: int, last: int, wave: int,
               field: tuple[float, float], mm_per_unit: float) -> tuple[float, float]:
    """Get the geometric segment sum and the native optical path between two intercepts."""
    ray_args = (wave, *field, 0.0, 0.0)
    # Coordinate breaks change the frame. Consecutive physical intercepts
    # define each straight segment, including when the beam folds back.
    indices = [first, *(i for i in range(first + 1, last)
                        if not is_coordinate_break(session.lde.GetSurfaceAt(i))), last]
    points = [tuple(_ray(session, axis, i, *ray_args) for axis in ("RAGX", "RAGY", "RAGZ"))
              for i in indices]
    length = math.fsum(math.dist(a, b) for a, b in zip(points, points[1:]))
    # Subtract the native OPTH values so the starting reference plane cancels.
    opl = _ray(session, "OPTH", last, *ray_args) - _ray(session, "OPTH", first, *ray_args)
    if not (math.isfinite(length) and math.isfinite(opl)):
        raise RuntimeError("OpticStudio returned a non-finite chief-ray path.")
    return length * mm_per_unit, opl * mm_per_unit


def trace_cases(session: ZemaxSession, field_number=None, wave_number=None):
    """Yield report coordinates and normalized ray coordinates for the active configuration."""
    fields = _normalized_fields(session)
    field_type = str(session.system_data.Fields.GetFieldType())
    wavelengths = session.system_data.Wavelengths
    n_waves = int(wavelengths.NumberOfWavelengths)
    if field_number is not None and not 1 <= field_number <= len(fields):
        raise ValueError(f"Field number must be between 1 and {len(fields)}.")
    if wave_number is not None and not 1 <= wave_number <= n_waves:
        raise ValueError(f"Wavelength number must be between 1 and {n_waves}.")
    waves = [wave_number] if wave_number is not None else range(1, n_waves + 1)
    for number, x, y, hx, hy in fields:
        if field_number is not None and field_number != number:
            continue
        for wave in waves:
            yield {
                "configuration": int(session.oss.MCE.CurrentConfiguration),
                "field": number, "field_type": field_type, "field_x": x, "field_y": y,
                "wavelength": wave, "wavelength_um": float(wavelengths.GetWavelength(wave).Wavelength),
            }, (hx, hy)


def measure_spots(
    session: ZemaxSession, *, samples_across: int = 11,
    field_number: int | None = None, wave_number: int | None = None,
    path: tuple[int, int] | None = None,
) -> list[dict]:
    """Measure the active sequential configuration over selected fields and wavelengths."""
    if session.oss.Mode != "Sequential":
        raise ValueError("Spot and chief-ray path reports require a sequential lens.")
    scale = lens_scale(session.system_data)
    image = int(session.lde.NumberOfSurfaces) - 1
    if path is not None:
        start, end = path
        if not 1 <= start < end <= image:
            raise ValueError("Select a first path surface ahead of the last, starting at surface 1 or later.")
        if end == image and bool(session.system_data.Aperture.AFocalImageSpace):
            raise ValueError("For an afocal system, end the path before the image surface.")
        path_labels = {
            "path_first_comment": str(session.lde.GetSurfaceAt(start).Comment or ""),
            "path_last_comment": str(session.lde.GetSurfaceAt(end).Comment or ""),
        }
    pupil = pupil_grid(samples_across)
    rows = []
    for case, field in trace_cases(session, field_number, wave_number):
        wave = case["wavelength"]
        rays = trace_normalized_rays(session, image, pupil, wave, field=field)
        result = dict(case, pupil_grid=samples_across, **spot_statistics(rays, scale))
        if path is not None:
            chief = rays[0] if end == image else trace_normalized_rays(
                session, end, [(0.0, 0.0)], wave, field=field)[0]
            length, opl = chief_path(session, start, end, wave, field, scale) if chief.valid else (None, None)
            result.update(path_first_surface=start, path_last_surface=end, **path_labels, geometric_path_mm=length,
                          optical_path_mm=opl, chief_valid=chief.valid, chief_error_code=chief.error_code,
                          chief_vignetted_at=chief.vignetted_at,
                          chief_x_mm=chief.x * scale if chief.valid else None,
                          chief_y_mm=chief.y * scale if chief.valid else None)
        rows.append(result)
    return rows


def write_rows(path: Path, rows: list[dict], *, columns=None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns if columns is not None else list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def export_diffraction(session: ZemaxSession, output: Path, field: int, wave: int) -> None:
    """Save native analysis data and settings for one field and wavelength."""
    from zospy.analyses.mtf import FFTMTF
    from zospy.analyses.psf import FFTPSF
    from zospy.analyses.wavefront import WavefrontMap

    for name, analysis in (("fft_mtf", FFTMTF), ("fft_psf", FFTPSF), ("wavefront", WavefrontMap)):
        result = analysis(field=field, wavelength=wave, sampling="64x64").run(session.oss)
        if result.data is None:
            raise RuntimeError(f"OpticStudio returned no {name} data.")
        path = output / f"{name}.json"
        path.write_text(result.to_json(), encoding="utf-8")
        print(f"Saved {path}")


def export_report(session: ZemaxSession, output: Path, *, first=None, last=None,
                  samples_across: int = 11, field: int | None = None, wave: int | None = None,
                  diffraction: bool = False, all_configurations: bool = False,
                  mirror: str | None = None) -> int:
    if session.oss.Mode != "Sequential":
        raise ValueError("Use a sequential lens for this report. Use fringes for the Michelson model.")
    mce = session.oss.MCE
    configurations = (range(1, int(mce.NumberOfConfigurations) + 1) if all_configurations
                      else (int(mce.CurrentConfiguration),))
    rows = []
    with preserve_configuration(mce):
        for number in configurations:
            select_configuration(mce, number)
            start = 1 if first is None else find_surface(session.lde, first)
            end = int(session.lde.NumberOfSurfaces) - 1 if last is None else find_surface(session.lde, last)
            pose = {} if mirror is None else read_mirror_pose(session.oss, mirror)
            measured = measure_spots(session, samples_across=samples_across, field_number=field,
                                     wave_number=wave, path=(start, end))
            rows.extend(dict(row, **pose) for row in measured)
        path = output / "spot_and_path.csv"
        write_rows(path, rows)
        print(f"Saved {len(rows)} measurements across {len(configurations)} configuration(s) to {path}")
        if diffraction:
            for number in configurations:
                select_configuration(mce, number)
                folder = output / f"configuration_{number:03d}" if all_configurations else output
                folder.mkdir(parents=True, exist_ok=True)
                export_diffraction(session, folder, field or 1, wave or _primary_wavelength(session))
    return 0
