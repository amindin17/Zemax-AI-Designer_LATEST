"""Measure the Optos pupil scan and tune the second relay lens."""

from __future__ import annotations

import csv
import sys
from dataclasses import asdict, dataclass, fields
from itertools import product
from math import atan2, degrees, hypot, isfinite, sqrt
from pathlib import Path
from typing import Sequence

from my_designs.optos_slo.design import EYE_PUPIL_DIAMETER_MM, GALVO, PUPIL, make_design
from system_design.analysis import TracedRay, trace_normalized_rays
from system_design.design import PROJECT_ROOT, CheckedDesign, validate
from system_design.lens_builder import write_prescription
from system_design.session import ZemaxSession
from system_design.settings import apply_system_settings

# An 11 by 11 grid with points outside the circular entrance pupil removed.
# Put (0, 0) first so it is always the chief ray.
PUPIL_POINTS = [(0.0, 0.0)] + [
    (x / 5, y / 5) for x, y in product(range(-5, 6), repeat=2)
    if 0 < x*x + y*y <= 25
]


@dataclass(frozen=True)
class ScanSample:
    polygon_deg: float
    galvo_deg: float
    f1_chief_offset_mm: float | None
    pupil_chief_x_mm: float | None
    pupil_chief_y_mm: float | None
    pupil_walk_mm: float | None
    pupil_angle_x_deg: float | None
    pupil_angle_y_deg: float | None
    footprint_rms_radius_mm: float | None
    footprint_max_radius_from_pupil_center_mm: float | None
    pupil_pass_fraction: float
    ray_samples: int
    valid_rays: int
    chief_error_code: int
    chief_vignetted_at: int


def plan_scan(
    polygon_angles: Sequence[float],
    galvo_angles: Sequence[float],
    *,
    lens_shift_mm: float = 0.0,
) -> list[tuple[float, float, CheckedDesign]]:
    return [
        (polygon, galvo, validate(make_design(polygon, galvo, relay_lens_2_shift_mm=lens_shift_mm)))
        for polygon, galvo in product(polygon_angles, galvo_angles)
    ]


def write_scan_design(session: ZemaxSession, design: CheckedDesign) -> None:
    write_prescription(session, design.prescription)
    apply_system_settings(session, design)


def _measure(polygon: float, galvo: float, at_f1: TracedRay, beam: list[TracedRay]) -> ScanSample:
    chief = beam[0]
    valid = [ray for ray in beam if ray.valid]
    radii = [hypot(ray.x, ray.y) for ray in valid]
    rms_radius = None
    if valid:
        cx = sum(ray.x for ray in valid) / len(valid)
        cy = sum(ray.y for ray in valid) / len(valid)
        rms_radius = sqrt(sum((ray.x - cx)**2 + (ray.y - cy)**2 for ray in valid) / len(valid))

    # After three reflections the ray propagates along local -Z at F2.
    return ScanSample(
        polygon_deg=polygon,
        galvo_deg=galvo,
        f1_chief_offset_mm=hypot(at_f1.x, at_f1.y) if at_f1.valid else None,
        pupil_chief_x_mm=chief.x if chief.valid else None,
        pupil_chief_y_mm=chief.y if chief.valid else None,
        pupil_walk_mm=hypot(chief.x, chief.y) if chief.valid else None,
        pupil_angle_x_deg=degrees(atan2(chief.l, -chief.n)) if chief.valid else None,
        pupil_angle_y_deg=degrees(atan2(chief.m, -chief.n)) if chief.valid else None,
        footprint_rms_radius_mm=rms_radius,
        footprint_max_radius_from_pupil_center_mm=max(radii, default=None),
        pupil_pass_fraction=sum(radius <= EYE_PUPIL_DIAMETER_MM / 2 for radius in radii) / len(beam),
        ray_samples=len(beam),
        valid_rays=len(valid),
        chief_error_code=chief.error_code,
        chief_vignetted_at=chief.vignetted_at,
    )


def trace_scan(
    session: ZemaxSession,
    cases: Sequence[tuple[float, float, CheckedDesign]],
) -> list[ScanSample]:
    samples = []
    for polygon, galvo, design in cases:
        try:
            write_scan_design(session, design)
            planes = design.prescription.names
            f1 = trace_normalized_rays(session, planes[GALVO], [(0.0, 0.0)], design.primary_wavelength)
            beam = trace_normalized_rays(session, planes[PUPIL], PUPIL_POINTS, design.primary_wavelength)
            samples.append(_measure(polygon, galvo, f1[0], beam))
        except Exception as exc:
            raise RuntimeError(f"Polygon {polygon:+g}°, galvo {galvo:+g}°: {exc}") from exc
    return samples


def write_csv(path: Path, samples: list[ScanSample]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=[field.name for field in fields(ScanSample)])
        writer.writeheader()
        writer.writerows(asdict(sample) for sample in samples)


def run_scan(polygon_angles: Sequence[float], galvo_angles: Sequence[float], csv_path: Path) -> int:
    """Trace the requested poses in a separate OpticStudio instance."""
    cases = plan_scan(polygon_angles, galvo_angles)
    with ZemaxSession("standalone") as session:
        samples = trace_scan(session, cases)
    write_csv(csv_path, samples)

    print(f"Saved {len(samples)} scan positions to {csv_path}")
    if any(sample.pupil_walk_mm is None or sample.f1_chief_offset_mm is None for sample in samples):
        print("At least one chief ray failed or was vignetted. See the trace status in the CSV.",
              file=sys.stderr)
        return 1
    print(f"Worst pupil walk {max(sample.pupil_walk_mm for sample in samples):.4f} mm")
    print(f"Lowest sampled pupil pass fraction {min(sample.pupil_pass_fraction for sample in samples):.1%}")
    return 0


def optimise(
    polygon_angles: Sequence[float],
    galvo_angles: Sequence[float],
    *,
    span_mm: float,
    steps: int,
) -> int:
    """Grid search over the second lens position, keeping the scanner pivots fixed."""
    if not isfinite(span_mm) or span_mm <= 0.0:
        raise ValueError("--span-mm must be a positive finite distance.")
    if steps < 3 or steps % 2 == 0:
        raise ValueError("--steps must be an odd integer of at least 3.")
    half = steps // 2
    shifts = [span_mm * index / half for index in range(-half, half + 1)]

    output = PROJECT_ROOT / "output"
    model_path = output / "optos_slo_optimised.zmx"
    csv_path = output / "optos_slo_optimised_scan.csv"
    best = None
    plans = [(shift, plan_scan(polygon_angles, galvo_angles, lens_shift_mm=shift))
             for shift in shifts]
    with ZemaxSession("standalone") as session:
        for shift, plan in plans:
            samples = trace_scan(session, plan)
            if any(sample.pupil_walk_mm is None or sample.f1_chief_offset_mm is None
                   for sample in samples):
                print(f"Lens 2 {shift:+.3f} mm  rejected: chief ray failed or was vignetted", flush=True)
                continue
            worst_pass = min(sample.pupil_pass_fraction for sample in samples)
            worst_walk = max(sample.pupil_walk_mm for sample in samples)
            score = (-worst_pass, worst_walk, abs(shift))
            print(f"Lens 2 {shift:+.3f} mm  worst walk {worst_walk:.4f} mm  "
                  f"lowest sampled pass {worst_pass:.1%}", flush=True)
            if best is None or score < best[0]:
                best = score, shift, samples

        if best is None:
            raise RuntimeError("None of the candidates traced the chief ray at every scan position.")
        _, shift, samples = best
        write_scan_design(session, validate(make_design(relay_lens_2_shift_mm=shift)))
        session.save(model_path)
    write_csv(csv_path, samples)
    print(f"Selected lens 2 shift {shift:+.3f} mm")
    print(f"Saved the nominal model to {model_path}")
    print(f"Saved the winning scan to {csv_path}")
    return 0
