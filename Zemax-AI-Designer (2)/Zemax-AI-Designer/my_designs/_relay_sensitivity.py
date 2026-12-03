"""One-at-a-time alignment sweeps on the sequential 4f reference relay."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import Path

from system_design.design import validate
from system_design.lens_builder import write_prescription
from system_design.report import measure_spots, pupil_grid, write_rows
from system_design.session import ZemaxSession
from system_design.settings import apply_system_settings
from system_design.surfaces import CircularAperture

DEFAULT_SPANS = {"spacing": 0.1, "defocus": 0.1, "decenter": 0.05, "tilt": 0.1}
LENS_CLEAR_RADIUS_MM = 8.0


@dataclass(frozen=True)
class Perturbation:
    name: str
    offset: float

    @property
    def unit(self) -> str:
        return "deg" if self.name == "tilt" else "mm"


def plan_sweep(spans: dict[str, float], steps: int) -> list[Perturbation]:
    from my_designs import relay_4f

    if steps < 3 or steps % 2 == 0:
        raise ValueError("Use an odd number of sweep steps of at least 3.")
    if not all(math.isfinite(span) and span >= 0 for span in spans.values()):
        raise ValueError("Sweep spans must be finite and at least zero.")
    if not any(spans.values()):
        raise ValueError("Set at least one sweep span above zero.")
    if spans["spacing"] >= relay_4f.focus_2_mm or spans["defocus"] >= relay_4f.focus_2_mm:
        raise ValueError("Spacing and defocus sweeps must leave positive air gaps.")
    if spans["tilt"] >= 90:
        raise ValueError("Use a tilt span smaller than 90 degrees.")
    half = steps // 2
    return [Perturbation("nominal", 0.0)] + [
        Perturbation(name, span * index / half)
        for name, span in spans.items() if span
        for index in range(-half, half + 1) if index
    ]


def _perturb(lde, case: Perturbation, front: int, back: int) -> None:
    if case.name == "nominal":
        return
    if case.name == "spacing":
        lde.GetSurfaceAt(front - 1).Thickness += case.offset
        lde.GetSurfaceAt(back).Thickness -= case.offset
    elif case.name == "defocus":
        lde.GetSurfaceAt(back).Thickness += case.offset
    else:
        import zospy as zp

        # The native tool restores the downstream coordinate system. The pivot
        # is the front vertex of lens 2 in its local frame.
        settings = lde.GetTool_TiltDecenterElements()
        settings.FirstSurface, settings.LastSurface = front, back
        settings.GlobalCoordinates = False
        settings.PivotX = settings.PivotY = settings.PivotZ = 0.0
        settings.DecenterX = settings.DecenterY = 0.0
        settings.TiltX = settings.TiltY = settings.TiltZ = 0.0
        settings.Order = zp.constants.Editors.LDE.TiltDecenterOrderType.Decenter_Tilt
        if case.name == "decenter":
            settings.DecenterY = case.offset
        else:
            settings.TiltX = case.offset
        error = lde.RunTool_TiltDecenterElements(settings)
        if error is not None:
            raise RuntimeError(f"OpticStudio could not apply {case.name} {case.offset:+g}: {error}")


def _difference(result: dict, baseline: dict) -> dict:
    rms, nominal = result["spot_rms_um"], baseline["spot_rms_um"]
    return {
        "delta_rms_um": None if rms is None or nominal is None else rms - nominal,
        "pass_fraction_change": result["pupil_pass_fraction"] - baseline["pupil_pass_fraction"],
    }


def rank_sweep(rows: list[dict], spans: dict[str, float]) -> list[dict]:
    """Rank coverage failures first, then the largest measured spot degradation."""
    ranking = []
    for name, span in spans.items():
        if not span:
            continue
        cases = [row for row in rows if row["perturbation"] == name]
        measured = [case for case in cases if case["delta_rms_um"] is not None]
        worst = max(measured, key=lambda row: row["delta_rms_um"], default=None)
        ranking.append({
            "perturbation": name,
            "span": span,
            "unit": cases[0]["unit"],
            "unmeasurable_cases": len(cases) - len(measured),
            "lowest_pass_fraction": min(case["pupil_pass_fraction"] for case in cases),
            "worst_delta_rms_um": None if worst is None else worst["delta_rms_um"],
            "worst_offset": None if worst is None else worst["offset"],
            "worst_field": None if worst is None else worst["field"],
            "worst_wavelength_um": None if worst is None else worst["wavelength_um"],
        })
    return sorted(ranking, key=lambda row: (
        row["unmeasurable_cases"],
        float("-inf") if row["worst_delta_rms_um"] is None else row["worst_delta_rms_um"],
    ), reverse=True)


def sweep(output: Path, spans: dict[str, float], *, steps: int = 3, samples_across: int = 11,
          plan_only: bool = False) -> int:
    cases = plan_sweep(spans, steps)
    pupil_grid(samples_across)
    if plan_only:
        for case in cases:
            print(f"{case.name:>8}  {case.offset:+g} {case.unit}")
        return 0

    from my_designs import relay_4f

    design = validate(relay_4f.design)
    prescription = design.prescription
    # Keep the clear apertures fixed across the trials. A moving automatic
    # aperture could hide ray loss that matters for a physical relay.
    aperture = CircularAperture(LENS_CLEAR_RADIUS_MM)
    rows = tuple(replace(row, aperture=aperture) if row.name.startswith("lens ") else row
                 for row in prescription.rows)
    prescription = replace(prescription, rows=rows)
    front = prescription.names[f"lens 2 (f={relay_4f.FOCAL_LENGTH_2_MM:g}) front"]
    back = front + 1
    results = []
    baseline = {}
    with ZemaxSession("standalone") as session:
        for case in cases:
            print(f"Tracing {case.name} {case.offset:+g} {case.unit}", flush=True)
            write_prescription(session, prescription)
            apply_system_settings(session, design)
            _perturb(session.lde, case, front, back)
            for row in measure_spots(session, samples_across=samples_across):
                key = row["field"], row["wavelength"]
                if case.name == "nominal":
                    baseline[key] = row
                results.append(dict(perturbation=case.name, offset=case.offset, unit=case.unit, **row,
                                    **_difference(row, baseline[key])))

    write_rows(output / "relay_sweep.csv", results)
    ranking = rank_sweep(results, spans)
    write_rows(output / "relay_ranking.csv", ranking)
    for number, row in enumerate(ranking, start=1):
        rms = row["worst_delta_rms_um"]
        delta = "unmeasurable" if rms is None else f"{rms:+.3f} µm"
        print(f"{number}. {row['perturbation']}: worst sampled RMS change {delta}, "
              f"{row['unmeasurable_cases']} unmeasurable measurements")
    print(f"Saved sweep and ranking to {output}")
    return 0
