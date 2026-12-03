"""Measure one-at-a-time alignment errors on a user-selected lens group."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from system_design.alignment import Alignment, stage_alignment
from system_design.configurations import select_configuration
from system_design.design import PROJECT_ROOT
from system_design.geometry import lens_scale
from system_design.motion import _translate
from system_design.report import case_key, measure_spots, pupil_grid, write_rows
from system_design.review import AnalysisLimits, measurement_issues
from system_design.session import find_surface, read_lens
from system_design.settings import _num

AXES = {
    "decenter_x": ("dx_mm", "mm"),
    "decenter_y": ("dy_mm", "mm"),
    "tilt_x": ("tilt_x_deg", "deg"),
    "tilt_y": ("tilt_y_deg", "deg"),
    "tilt_z": ("tilt_z_deg", "deg"),
    "axial": ("", "mm"),
}


@dataclass(frozen=True)
class Trial:
    axis: str
    offset: float
    unit: str


def plan_alignment_sweep(spans: dict[str, float], steps: int) -> list[Trial]:
    """Start at nominal and sample each specified axis on both sides."""
    if type(steps) is not int or steps < 3 or steps % 2 == 0:
        raise ValueError("Use an odd number of alignment steps of at least 3.")
    if spans.keys() - AXES.keys():
        raise ValueError(f"Unknown alignment axes: {', '.join(sorted(spans.keys() - AXES.keys()))}.")
    half = steps // 2
    cases = [Trial("nominal", 0.0, "")]
    for axis, span in spans.items():
        span = _num(f"{axis} half-span", span)
        if span < 0:
            raise ValueError(f"The {axis} half-span must be at least zero.")
        if span:
            cases.extend(Trial(axis, span * (i / half), AXES[axis][1]) for i in range(-half, half + 1) if i)
    if len(cases) == 1:
        raise ValueError("Set at least one alignment half-span above zero.")
    return cases


def _measure(source, trial, active, configurations, first, last, pivot_z_mm, samples_across, field, wave):
    # Each case starts from the primary prescription with no earlier trial edits.
    with source.staged_session() as view:
        select_configuration(view.oss.MCE, active)
        if trial.axis == "axial":
            _translate(view.oss, first, last, trial.offset)
        elif trial.axis != "nominal":
            parameter, _ = AXES[trial.axis]
            stage_alignment(view, first, last, Alignment(pivot_z_mm=pivot_z_mm, **{parameter: trial.offset}))
        rows = []
        for number in configurations:
            select_configuration(view.oss.MCE, number)
            view.oss.update_status()
            rows.extend(measure_spots(view, samples_across=samples_across, field_number=field, wave_number=wave))
    if not rows:
        raise RuntimeError("OpticStudio returned no measured fields or wavelengths.")
    return rows


def _compare_trial(trial: Trial, rows: list[dict], baseline: dict, limits: AnalysisLimits) -> list[dict]:
    if {case_key(row) for row in rows} != baseline.keys():
        raise RuntimeError("The trial returned different configurations, fields or wavelengths from the baseline.")
    results = []
    for row in rows:
        reference = baseline[case_key(row)]
        delta_spot = None
        if min(row["valid_rays"], reference["valid_rays"]) >= 2:
            delta_spot = row["spot_rms_um"] - reference["spot_rms_um"]
        centroid = None
        if min(row["valid_rays"], reference["valid_rays"]) >= 1:
            centroid = 1000.0 * math.hypot(row["centroid_x_mm"] - reference["centroid_x_mm"],
                                          row["centroid_y_mm"] - reference["centroid_y_mm"])
        issues = measurement_issues(row, limits)
        results.append(dict(axis=trial.axis, offset=trial.offset, unit=trial.unit, **row,
                            delta_rms_um=delta_spot,
                            delta_pupil_pass_fraction=row["pupil_pass_fraction"] - reference["pupil_pass_fraction"],
                            centroid_shift_um=centroid, max_rms_limit_um=limits.max_rms_um,
                            min_pass_fraction_limit=limits.min_pass_fraction,
                            passes_limits=not issues, issues=" | ".join(issues)))
    return results


def _trial_summary(trial, rows, error=""):
    measured = [row for row in rows if row["delta_rms_um"] is not None]
    worst = max(measured, key=lambda row: row["delta_rms_um"], default=None)
    return dict(
        axis=trial.axis, offset=trial.offset, unit=trial.unit, error=error,
        measured_cases=len(rows), cases_outside_limits=sum(not row["passes_limits"] for row in rows),
        unmeasurable_cases=sum(row["valid_rays"] < 2 for row in rows),
        passes_limits=bool(rows) and all(row["passes_limits"] for row in rows),
        lowest_pupil_pass_fraction=min((row["pupil_pass_fraction"] for row in rows), default=None),
        greatest_pupil_loss=max((max(0.0, -row["delta_pupil_pass_fraction"]) for row in rows), default=None),
        worst_delta_rms_um=worst["delta_rms_um"] if worst else None,
        worst_configuration=worst["configuration"] if worst else None,
        worst_field=worst["field"] if worst else None,
        worst_wavelength_um=worst["wavelength_um"] if worst else None,
        greatest_centroid_shift_um=max((row["centroid_shift_um"] for row in rows
                                       if row["centroid_shift_um"] is not None), default=None),
    )


def _paired_span(trials: list[dict], nominal_passes: bool) -> float | None:
    if not nominal_passes:
        return None
    passing = {row["offset"]: row["passes_limits"] for row in trials}
    radius = 0.0
    for distance in sorted({abs(offset) for offset in passing}):
        if not (passing.get(-distance) and passing.get(distance)):
            break
        radius = distance
    return radius


def rank_alignment_trials(trials: list[dict], *, check_limits: bool) -> list[dict]:
    """Rank the sampled errors by coverage failures, pupil loss and RMS growth."""
    nominal_passes = trials[0]["passes_limits"]
    axes = dict.fromkeys(row["axis"] for row in trials if row["axis"] != "nominal")
    ranking = []
    for axis in axes:
        cases = [row for row in trials if row["axis"] == axis]
        measured = [row for row in cases if row["worst_delta_rms_um"] is not None]
        worst = max(measured, key=lambda row: row["worst_delta_rms_um"], default=None)
        ranking.append(dict(
            axis=axis, unit=cases[0]["unit"], tested_half_span=max(abs(row["offset"]) for row in cases),
            passing_symmetric_span=_paired_span(cases, nominal_passes) if check_limits else None,
            failed_trials=sum(bool(row["error"]) for row in cases),
            unmeasurable_cases=sum(row["unmeasurable_cases"] for row in cases),
            greatest_pupil_loss=max((row["greatest_pupil_loss"] for row in cases
                                     if row["greatest_pupil_loss"] is not None), default=None),
            worst_delta_rms_um=worst["worst_delta_rms_um"] if worst else None,
            worst_offset=worst["offset"] if worst else None,
            worst_configuration=worst["worst_configuration"] if worst else None,
            worst_field=worst["worst_field"] if worst else None,
            worst_wavelength_um=worst["worst_wavelength_um"] if worst else None,
        ))
    return sorted(ranking, key=lambda row: (
        row["failed_trials"], row["unmeasurable_cases"], row["greatest_pupil_loss"] or 0.0,
        row["worst_delta_rms_um"] if row["worst_delta_rms_um"] is not None else -math.inf,
    ), reverse=True)


def sweep_alignment(first, last, *, lens: Path | None = None,
                    decenter_mm: float = 0.05, tilt_deg: float = 0.1, axial_mm: float = 0.0,
                    roll_deg: float = 0.0, pivot_z_mm: float = 0.0, steps: int = 3, samples_across: int = 11,
                    configuration: int | None = None, field: int | None = None, wave: int | None = None,
                    max_rms_um: float | None = None, min_pass_fraction: float | None = None,
                    output: Path = PROJECT_ROOT / "output" / "alignment_sweep", plan_only: bool = False,
                    debug: bool = False) -> int:
    """Trace nominal and perturbed models and export per-case and ranked results."""
    spans = dict(decenter_x=decenter_mm, decenter_y=decenter_mm, tilt_x=tilt_deg, tilt_y=tilt_deg,
                 tilt_z=roll_deg, axial=axial_mm)
    plan = plan_alignment_sweep(spans, steps)
    pivot = _num("Pivot Z (mm)", pivot_z_mm)
    pupil_grid(samples_across)
    limits = AnalysisLimits(max_rms_um=max_rms_um, min_pass_fraction=min_pass_fraction)
    limits.validate(False)
    if plan_only:
        for trial in plan:
            print(f"{trial.axis:<12} {trial.offset:+g} {trial.unit}".rstrip())
        return 0

    with read_lens(lens) as (source, _):
        if lens_scale(source.system_data) != 1.0:
            raise ValueError("Set Lens Units to millimetres in OpticStudio for the alignment sweep.")
        first, last = find_surface(source.lde, first), find_surface(source.lde, last)
        if first > last or last == int(source.lde.NumberOfSurfaces) - 1:
            raise ValueError("Select a surface range in light-path order, ending before the image.")
        active = int(source.oss.MCE.CurrentConfiguration)
        configurations = ((configuration,) if configuration is not None
                          else range(1, int(source.oss.MCE.NumberOfConfigurations) + 1))
        baseline_rows = _measure(source, plan[0], active, configurations, first, last, pivot, samples_across, field, wave)
        baseline = {case_key(row): row for row in baseline_rows}
        samples = _compare_trial(plan[0], baseline_rows, baseline, limits)
        trials = [_trial_summary(plan[0], samples)]
        for trial in plan[1:]:
            print(f"Tracing {trial.axis} {trial.offset:+g} {trial.unit}", flush=True)
            try:
                measured = _measure(source, trial, active, configurations, first, last, pivot, samples_across, field, wave)
                result = _compare_trial(trial, measured, baseline, limits)
            except Exception as exc:
                if debug:
                    raise
                error = str(exc) or type(exc).__name__
                print(f"  Trial failed: {error}")
                trials.append(_trial_summary(trial, [], error))
            else:
                samples.extend(result)
                trials.append(_trial_summary(trial, result))

    output = Path(output)
    ranking = rank_alignment_trials(trials, check_limits=max_rms_um is not None or min_pass_fraction is not None)
    write_rows(output / "alignment_sweep.csv", samples)
    write_rows(output / "alignment_trials.csv", trials)
    write_rows(output / "alignment_ranking.csv", ranking)
    failures = sum(bool(row["error"]) for row in trials)
    print(f"Saved {len(trials)} trials and the axis ranking to {output}.")
    if failures:
        print(f"{failures} trial(s) could not be measured. See alignment_trials.csv.")
    return int(bool(failures))
