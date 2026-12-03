"""Compare sequential ray measurements and check optical requirements offline."""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path

from system_design.report import CASE_COLUMNS, case_key, write_rows

RAY_COUNTS = ("valid_rays", "vignetted_rays", "failed_rays")
CASE_VALUES = ("field_x", "field_y", "wavelength_um")
REQUIRED_COLUMNS = {*CASE_COLUMNS, *CASE_VALUES, *RAY_COUNTS, "spot_rms_um", "pupil_pass_fraction"}


@dataclass(frozen=True)
class AnalysisLimits:
    """Optional limits applied to each configuration, field and wavelength."""

    max_rms_um: float | None = None
    min_pass_fraction: float | None = None
    max_rms_increase_um: float | None = None
    max_opl_change_mm: float | None = None
    min_opl_mm: float | None = None
    max_opl_mm: float | None = None

    def validate(self, has_baseline: bool) -> None:
        for name, value in (
            ("Maximum RMS radius", self.max_rms_um),
            ("Maximum RMS increase", self.max_rms_increase_um),
            ("Maximum OPL change", self.max_opl_change_mm),
        ):
            if value is not None and (not math.isfinite(value) or value < 0):
                raise ValueError(f"{name} must be finite and at least zero.")
        if self.min_pass_fraction is not None and not 0 <= self.min_pass_fraction <= 1:
            raise ValueError("Use a minimum pupil pass fraction from 0 to 1.")
        if any(bound is not None and not math.isfinite(bound) for bound in (self.min_opl_mm, self.max_opl_mm)):
            raise ValueError("Use finite optical path length limits in mm.")
        if self.min_opl_mm is not None and self.max_opl_mm is not None and self.min_opl_mm > self.max_opl_mm:
            raise ValueError("The minimum optical path length exceeds the maximum.")
        if not has_baseline and (self.max_rms_increase_um is not None or self.max_opl_change_mm is not None):
            raise ValueError("An RMS increase or OPL change limit requires --baseline.")


def _number(row: dict, name: str, *, optional: bool = False) -> float | None:
    raw = row.get(name)
    if optional and not raw:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name} needs a numeric value.") from None
    if not math.isfinite(value):
        raise ValueError(f"{name} needs a finite value.")
    return value


def _measurement(row: dict) -> dict:
    if None in row or any(row.get(key) is None for key in REQUIRED_COLUMNS):
        raise ValueError("The row length does not match the CSV header.")
    numbers = {name: int(row[name]) for name in (*CASE_COLUMNS, *RAY_COUNTS)}
    if any(numbers[name] < 1 for name in CASE_COLUMNS) or any(numbers[name] < 0 for name in RAY_COUNTS):
        raise ValueError("Use positive case numbers and non-negative ray counts.")
    total = sum(numbers[name] for name in RAY_COUNTS)
    fraction = _number(row, "pupil_pass_fraction")
    if total < 1 or not 0 <= fraction <= 1 or not math.isclose(fraction, numbers["valid_rays"] / total, abs_tol=1e-8):
        raise ValueError("Pupil pass fraction must agree with the valid and total ray counts.")
    rms = _number(row, "spot_rms_um", optional=True)
    if rms is not None and rms < 0:
        raise ValueError("RMS spot radius must be at least zero.")
    values = {name: _number(row, name) for name in CASE_VALUES}
    return dict(row, **numbers, **values, pupil_rays=total, spot_rms_um=rms, pupil_pass_fraction=fraction,
                optical_path_mm=_number(row, "optical_path_mm", optional=True))


def read_measurements(path: Path) -> dict[tuple[int, int, int], dict]:
    """Read an analyze, diagnose or refocus CSV, with one unique row per case."""
    rows = {}
    with path.open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        headers = reader.fieldnames or []
        missing = REQUIRED_COLUMNS - set(headers)
        if missing:
            raise ValueError(f"{path} is missing columns {', '.join(sorted(missing))}. Use a ray measurement CSV.")
        if len(headers) != len(set(headers)):
            raise ValueError(f"{path} has duplicate column names.")
        for line in reader:
            try:
                row = _measurement(line)
                key = case_key(row)
                if key in rows:
                    raise ValueError(f"Duplicate case {key}.")
                rows[key] = row
            except ValueError as exc:
                raise ValueError(f"{path} at row {reader.line_num}: {exc}") from exc
    if not rows:
        raise ValueError(f"{path} has no measurement rows.")
    return rows


def _difference_in_setup(current: dict, baseline: dict) -> str:
    if any(not math.isclose(current[name], baseline[name], rel_tol=1e-10, abs_tol=1e-10) for name in CASE_VALUES):
        return "field coordinates or wavelength differ"
    for name, reason in (
        ("field_type", "field types differ"),
        ("pupil_grid", "pupil grids differ"),
        ("mirror_axis", "mirror axes differ"),
    ):
        if current.get(name) and baseline.get(name) and current[name] != baseline[name]:
            return reason
    if current["pupil_rays"] != baseline["pupil_rays"]:
        return "sampled ray counts differ"
    for name in ("mirror_tilt_deg", "optical_scan_deg"):
        current_angle, baseline_angle = _number(current, name, optional=True), _number(baseline, name, optional=True)
        if (current_angle is not None and baseline_angle is not None
                and not math.isclose(current_angle, baseline_angle, rel_tol=0.0, abs_tol=1e-8)):
            return "recorded mirror poses differ"
    return ""


def _same_path(current: dict, baseline: dict) -> bool:
    for end in ("first", "last"):
        a, b = (str(row.get(f"path_{end}_comment") or "").strip().casefold() for row in (current, baseline))
        if a and b:
            if a != b:
                return False
        else:
            a, b = (row.get(f"path_{end}_surface") for row in (current, baseline))
            if not a or a != b:
                return False
    return True


def _rms(row: dict) -> float | None:
    return row["spot_rms_um"] if row.get("valid_rays", 0) >= 2 else None


def _exceeds(value: float, limit: float) -> bool:
    return value > limit and not math.isclose(value, limit, rel_tol=1e-12, abs_tol=1e-9)


def measurement_issues(row: dict, limits: AnalysisLimits) -> list[str]:
    """Check absolute spot, pupil and chief-ray path requirements."""
    issues = []
    rms = _rms(row)
    if rms is None:
        issues.append("RMS spot unmeasurable")
    elif limits.max_rms_um is not None and _exceeds(rms, limits.max_rms_um):
        issues.append("RMS spot exceeds limit")
    if limits.min_pass_fraction is not None and _exceeds(limits.min_pass_fraction, row["pupil_pass_fraction"]):
        issues.append("pupil pass fraction below limit")
    if limits.min_opl_mm is not None or limits.max_opl_mm is not None:
        opl = row.get("optical_path_mm")
        if opl is None:
            issues.append("chief-ray OPL unavailable")
        elif limits.min_opl_mm is not None and _exceeds(limits.min_opl_mm, opl):
            issues.append("chief-ray OPL below minimum")
        elif limits.max_opl_mm is not None and _exceeds(opl, limits.max_opl_mm):
            issues.append("chief-ray OPL exceeds maximum")
    return issues


def _review_case(key, current: dict, baseline: dict, has_baseline: bool, limits: AnalysisLimits) -> dict:
    reasons = measurement_issues(current, limits) if current else ["case missing from current report"]
    rms, old_rms = _rms(current), _rms(baseline)
    coverage, old_coverage = current.get("pupil_pass_fraction"), baseline.get("pupil_pass_fraction")

    rms_delta = pass_delta = opl_delta = None
    if has_baseline and current:
        if not baseline:
            reasons.append("case missing from baseline")
        elif mismatch := _difference_in_setup(current, baseline):
            reasons.append(mismatch)
        else:
            pass_delta = coverage - old_coverage
            if rms is None or old_rms is None:
                reasons.append("RMS change unavailable")
            else:
                rms_delta = rms - old_rms
                if limits.max_rms_increase_um is not None and _exceeds(rms_delta, limits.max_rms_increase_um):
                    reasons.append("RMS increase exceeds limit")
            opl, old_opl = current["optical_path_mm"], baseline["optical_path_mm"]
            if opl is not None and old_opl is not None and _same_path(current, baseline):
                opl_delta = opl - old_opl
            if limits.max_opl_change_mm is not None:
                if opl_delta is None:
                    reasons.append("OPL change unavailable for matching path endpoints")
                elif _exceeds(abs(opl_delta), limits.max_opl_change_mm):
                    reasons.append("absolute OPL change exceeds limit")

    return dict(zip(CASE_COLUMNS, key), **{name: (current or baseline)[name] for name in CASE_VALUES},
                status="FAIL" if reasons else "PASS", issues=" | ".join(reasons),
                baseline_rms_um=old_rms, current_rms_um=rms, delta_rms_um=rms_delta,
                baseline_pupil_pass_fraction=old_coverage, current_pupil_pass_fraction=coverage,
                delta_pupil_pass_fraction=pass_delta, baseline_optical_path_mm=baseline.get("optical_path_mm"),
                current_optical_path_mm=current.get("optical_path_mm"), delta_optical_path_mm=opl_delta)


def review_analysis(current: Path, output: Path, *, baseline: Path | None = None,
                    limits: AnalysisLimits = AnalysisLimits()) -> int:
    """Write one result per measured case. Return 1 if a case fails review."""
    limits.validate(baseline is not None)
    if output.suffix.lower() != ".csv":
        raise ValueError("Use a .csv filename for the review.")
    inputs = (current,) if baseline is None else (current, baseline)
    if output.resolve() in {path.resolve() for path in inputs}:
        raise ValueError("Choose a review filename separate from the input measurement CSVs.")
    measured = read_measurements(current)
    reference = read_measurements(baseline) if baseline is not None else {}
    rows = [_review_case(key, measured.get(key, {}), reference.get(key, {}), baseline is not None, limits)
            for key in sorted(measured.keys() | reference.keys())]
    write_rows(output, rows)
    failures = [row for row in rows if row["status"] == "FAIL"]
    print(f"{len(rows) - len(failures)}/{len(rows)} cases passed. Saved {output}.")
    for row in failures[:8]:
        print(f'  Config {row["configuration"]}, field {row["field"]}, wave {row["wavelength"]} — {row["issues"]}')
    if len(failures) > 8:
        print(f"  See the CSV for {len(failures) - 8} more failed cases.")
    return int(bool(failures))
