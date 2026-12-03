"""Find a shared image-plane position using native sequential ray traces."""

from __future__ import annotations

import math
from pathlib import Path

from system_design.analysis import trace_normalized_rays
from system_design.configurations import (
    editable_thickness,
    preserve_configuration,
    require_shared_thickness,
    select_configuration,
    travel_sign,
)
from system_design.design import PROJECT_ROOT
from system_design.interrupt import INFINITE, _stage_edit
from system_design.report import case_key, pupil_grid, spot_statistics, trace_cases, write_rows
from system_design.settings import _num


def _offsets(span: float, steps: int) -> list[float]:
    span = _num("Focus span (mm)", span, positive=True)
    if type(steps) is not int or steps < 3 or steps % 2 == 0:
        raise ValueError("Use an odd number of focus steps of at least 3.")
    half = steps // 2
    return [0.0] + [span * (i / half) for i in range(-half, half + 1) if i]


def _image_gap(session, image, configurations) -> tuple[int, float]:
    lde, mce = session.lde, session.oss.MCE
    if image < 2:
        raise ValueError("Open a sequential lens with an optical surface before the image plane.")
    index = image - 1
    require_shared_thickness(mce, index)
    gaps = set()
    with preserve_configuration(mce):
        for configuration in configurations:
            select_configuration(mce, configuration)
            if bool(session.system_data.Aperture.AfocalImageSpace):
                raise ValueError(f"Configuration {configuration} has afocal image space. Refocus requires a finite image.")
            direction = travel_sign(lde, image)
            length = direction * editable_thickness(lde.GetSurfaceAt(index), index, configuration)
            if not 0 <= length < INFINITE:
                raise ValueError(f"Configuration {configuration} needs a finite, forward image-space gap.")
            gaps.add((direction, length))
    if len(gaps) != 1:
        raise ValueError("The image-space gap must have the same signed thickness and direction across configurations.")
    return gaps.pop()


def _trace_focus(session, image, configurations, pupil, samples_across, thickness):
    rows, passed = [], {}
    mce = session.oss.MCE
    with preserve_configuration(mce):
        for configuration in configurations:
            select_configuration(mce, configuration)
            session.oss.update_status()
            # A configuration or solve may override an assigned thickness.
            found = float(session.lde.GetSurfaceAt(image - 1).Thickness)
            if not math.isclose(found, thickness, abs_tol=1e-7, rel_tol=0.0):
                raise RuntimeError(f"Configuration {configuration} restored an image-space thickness of {found:g} mm.")
            for metadata, field in trace_cases(session):
                rays = trace_normalized_rays(session, image, pupil, metadata["wavelength"], field=field)
                passed[case_key(metadata)] = {i for i, ray in enumerate(rays) if ray.valid}
                rows.append(dict(metadata, pupil_grid=samples_across, **spot_statistics(rays, 1.0)))
    if not rows:
        raise RuntimeError("The lens returned no configurations, fields or wavelengths to trace.")
    return rows, passed


def _summarize(offset, length, rows, passed, baseline, min_pass_fraction) -> dict:
    if baseline.keys() != passed.keys():
        raise RuntimeError("The lens returned different trace cases during the focus sweep.")
    lost = sum(len(baseline[key] - passed[key]) for key in baseline)
    measured = [row for row in rows if row["valid_rays"] >= 2 and math.isfinite(row["spot_rms_um"])]
    worst = max(measured, key=lambda row: row["spot_rms_um"], default=None)
    coverage = min(row["pupil_pass_fraction"] for row in rows)
    reasons = []
    if lost:
        reasons.append("lost baseline rays")
    if len(measured) != len(rows):
        reasons.append("unmeasurable spot")
    if coverage < min_pass_fraction:
        reasons.append("below pupil pass limit")
    return {
        "offset_mm": offset, "image_gap_mm": length, "eligible": not reasons, "reason": ", ".join(reasons),
        "worst_rms_um": worst["spot_rms_um"] if worst else None,
        "worst_configuration": worst["configuration"] if worst else None,
        "worst_field": worst["field"] if worst else None,
        "worst_wavelength": worst["wavelength"] if worst else None,
        "lowest_pupil_pass_fraction": coverage, "lost_baseline_rays": lost,
        "measured_cases": len(rows),
    }


def _write_focus_report(output: Path, trials, before, after, chosen_offset: float | None) -> None:
    ordered = sorted(trials, key=lambda row: row["offset_mm"])
    write_rows(output / "focus_trials.csv", [dict(row, selected=row["offset_mm"] == chosen_offset) for row in ordered])
    write_rows(output / "focus_before.csv", before)
    write_rows(output / "focus_after.csv", after)
    print(f"Saved focus trials and before/after measurements to {output}.")


def _search(session, offsets, pupil, samples_across, min_pass_fraction, output: Path) -> bool:
    lde, mce = session.lde, session.oss.MCE
    image = int(lde.NumberOfSurfaces) - 1
    configurations = range(1, int(mce.NumberOfConfigurations) + 1)
    direction, original_gap = _image_gap(session, image, configurations)
    gap_row = lde.GetSurfaceAt(image - 1)
    before, baseline = _trace_focus(session, image, configurations, pupil, samples_across, direction * original_gap)
    nominal = _summarize(0.0, original_gap, before, baseline, baseline, min_pass_fraction)
    trials = [nominal]
    best = nominal if nominal["eligible"] else None
    print(f"Tracing {len(offsets)} focus positions across {len(configurations)} configuration(s).", flush=True)

    for offset in offsets[1:]:
        gap = original_gap + offset
        if not 0 <= gap < INFINITE:
            trials.append(dict.fromkeys(nominal) | {
                "offset_mm": offset, "image_gap_mm": gap, "eligible": False,
                "reason": "outside the finite image-space gap", "measured_cases": 0,
            })
            continue
        gap_row.Thickness = direction * gap
        rows, passed = _trace_focus(session, image, configurations, pupil, samples_across, direction * gap)
        trial = _summarize(offset, gap, rows, passed, baseline, min_pass_fraction)
        trials.append(trial)
        if trial["eligible"] and (best is None or (trial["worst_rms_um"], abs(offset))
                                  < (best["worst_rms_um"], abs(best["offset_mm"]))):
            best = trial

    if best is None:
        gap_row.Thickness = direction * original_gap
        _write_focus_report(output, trials, before, before, None)
        raise ValueError("No tested focus position met the ray coverage and spot criteria. Check focus_trials.csv.")
    if (best is nominal or (nominal["eligible"] and math.isclose(
            best["worst_rms_um"], nominal["worst_rms_um"], abs_tol=1e-6, rel_tol=0.0))):
        gap_row.Thickness = direction * original_gap
        _write_focus_report(output, trials, before, before, 0.0)
        print("The starting focus is already the best sampled position within 0.000001 µm RMS.")
        return False

    selected_thickness = direction * best["image_gap_mm"]
    gap_row.Thickness = selected_thickness
    # Re-trace the final state that would actually be saved.
    after, passed = _trace_focus(session, image, configurations, pupil, samples_across, selected_thickness)
    confirmed = _summarize(best["offset_mm"], best["image_gap_mm"], after, passed, baseline, min_pass_fraction)
    if not confirmed["eligible"] or not math.isclose(confirmed["worst_rms_um"], best["worst_rms_um"], abs_tol=1e-6):
        raise RuntimeError("The selected focus did not reproduce its measured result.")
    _write_focus_report(output, trials, before, after, best["offset_mm"])
    starting = "unmeasurable" if nominal["worst_rms_um"] is None else f'{nominal["worst_rms_um"]:.3f} µm'
    print(f'Best sampled shift {best["offset_mm"]:+g} mm. Worst-case RMS {starting} to {best["worst_rms_um"]:.3f} µm.')
    return True


def refocus(*, span_mm: float = 1.0, steps: int = 9, samples_across: int = 11, min_pass_fraction: float = 0.0,
            output: Path = PROJECT_ROOT / "output" / "refocus", save_as=None, ask_first: bool = True,
            preview_only: bool = False, debug: bool = False) -> int:
    """Stage the best sampled focus and save it as a new lens if approved."""
    offsets = _offsets(span_mm, steps)
    pupil = pupil_grid(samples_across)
    minimum = _num("Minimum pupil pass fraction", min_pass_fraction)
    if not 0 <= minimum <= 1:
        raise ValueError("Use a minimum pupil pass fraction from 0 to 1.")
    return _stage_edit(lambda view: _search(view, offsets, pupil, samples_across, minimum, Path(output)),
                       ask_first=ask_first, save_as=save_as, preview_only=preview_only,
                       base_configuration=None, debug=debug)
