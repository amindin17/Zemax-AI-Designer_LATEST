"""Run native FFT image-quality analyses and check optical targets."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from system_design.configurations import preserve_configuration, select_configuration
from system_design.design import PROJECT_ROOT
from system_design.diffraction import MTFCurve, PSFGrid, mtf_curve, psf_grid, psf_metrics
from system_design.report import CASE_COLUMNS, trace_cases, write_rows
from system_design.session import read_lens
from system_design.settings import _num

DEFAULT_FREQUENCIES = (25.0, 50.0, 100.0)
SAMPLINGS = (32, 64, 128, 256)
CURVE_CASE = (*CASE_COLUMNS, "wavelength_um")
CURVE_COLUMNS = (*CURVE_CASE, "frequency_lp_mm", "tangential_mtf", "sagittal_mtf")
PSF_COLUMNS = (
    "psf_centroid_x_um", "psf_centroid_y_um", "psf_pixel_x_um", "psf_pixel_y_um",
    "psf_window_x_um", "psf_window_y_um", "psf_r50_um", "psf_r80_um", "psf_r80_inside_window",
    "psf_border_energy_fraction", "sampled_strehl",
)


def _frequency(value) -> float:
    frequency = _num("Image-space frequency (lp/mm)", value)
    if frequency < 0:
        raise ValueError("Image-space frequencies must be at least zero.")
    return frequency


def _unit_fraction(name: str, value) -> float:
    fraction = _num(name, value)
    if not 0 <= fraction <= 1:
        raise ValueError(f"{name} must be from 0 to 1.")
    return fraction


def _targets(targets) -> dict[float, float]:
    result = {}
    for frequency, minimum in targets:
        frequency = _frequency(frequency)
        if frequency in result:
            raise ValueError(f"Give only one MTF target at {frequency:g} lp/mm.")
        result[frequency] = _unit_fraction("Minimum MTF", minimum)
    return result


def _native_data(result):
    messages = [message.Message.strip() for message in result.messages if message.Message.strip()]
    if result.data is None:
        raise RuntimeError(" | ".join(messages) or "OpticStudio returned no data.")
    if any("aliasing" in message.casefold() for message in messages):
        raise RuntimeError(" | ".join(messages))
    return result.data, " | ".join(messages)


def _measure_mtf(system, case: dict, sampling: int):
    from zospy.analyses.mtf import FFTMTF

    result = FFTMTF(field=case["field"], wavelength=case["wavelength"], sampling=sampling,
                    mtf_type="Modulation", show_diffraction_limit=False).run(system)
    data, messages = _native_data(result)
    return mtf_curve(data), messages


def _measure_psf(system, case: dict, sampling: int, raw_output: Path | None):
    from zospy.analyses.psf import FFTPSF

    # Keep the full zero-padded FFT image grid and native diffraction-peak normalization.
    result = FFTPSF(field=case["field"], wavelength=case["wavelength"], sampling=sampling,
                    display=2 * sampling, psf_type="Linear", normalize=False).run(system)
    data, messages = _native_data(result)
    grid = psf_grid(data)
    measured = psf_metrics(grid)
    measured["psf_grid_file"] = ""
    if raw_output is not None:
        raw_output.mkdir(parents=True, exist_ok=True)
        name = f'config_{case["configuration"]:03d}_field_{case["field"]:03d}_wave_{case["wavelength"]:03d}.json'
        (raw_output / name).write_text(result.to_json(), encoding="utf-8")
        measured["psf_grid_file"] = f"psf/{name}"
    return grid, measured, messages


def _sample_mtf(curve: MTFCurve | None, case: dict, frequencies, targets: dict) -> list[dict]:
    samples = []
    for frequency in frequencies:
        values = curve.at(frequency) if curve else None
        tangential, sagittal = values if values is not None else (None, None)
        worst = min(values) if values is not None else None
        required = targets.get(frequency)
        if worst is None:
            status = "UNAVAILABLE"
        elif required is None:
            status = "MEASURED"
        else:
            status = "PASS" if worst >= required or math.isclose(worst, required, abs_tol=1e-9) else "FAIL"
        samples.append(dict(case, frequency_lp_mm=frequency, tangential_mtf=tangential,
                            sagittal_mtf=sagittal, lower_mtf=worst, required_mtf=required, status=status))
    return samples


def _check_psf(metrics: dict, r80_limit, strehl_limit) -> list[str]:
    issues = []
    if r80_limit is not None:
        if not metrics["psf_r80_inside_window"]:
            issues.append("Sampled R80 extends beyond the inscribed PSF window.")
        elif metrics["psf_r80_um"] > r80_limit:
            issues.append("PSF R80 exceeds limit.")
    if strehl_limit is not None and metrics["sampled_strehl"] < strehl_limit:
        issues.append("Sampled Strehl below limit.")
    return issues


def _plot_report(path: Path, case: dict, curve: MTFCurve | None, grid: PSFGrid, metrics: dict,
                 samples: list[dict]) -> None:
    try:
        from matplotlib.colors import LogNorm
        from matplotlib.figure import Figure
        from matplotlib.patches import Circle
    except ImportError as exc:
        raise RuntimeError("The CSV reports are saved. Install matplotlib in this interpreter to use --plot.") from exc

    fig = Figure(figsize=(9.4, 4.4), layout="constrained")
    mtf, psf = fig.subplots(1, 2)
    fig.suptitle(f'Configuration {case["configuration"]}, field {case["field"]}, {case["wavelength_um"]:g} µm')
    if curve is not None:
        mtf.plot(curve.frequency, curve.tangential, color="#2166ac", label="Tangential")
        mtf.plot(curve.frequency, curve.sagittal, color="#b2182b", linestyle="--", label="Sagittal")
        targets = [(row["frequency_lp_mm"], row["required_mtf"]) for row in samples
                   if row["required_mtf"] is not None and row["lower_mtf"] is not None]
        if targets:
            x, y = zip(*targets)
            mtf.scatter(x, y, color="#323840", marker="D", s=20, label="Minimum target")
        mtf.legend()
    else:
        mtf.text(0.5, 0.5, "MTF unavailable", ha="center", transform=mtf.transAxes)
    mtf.set(title="FFT MTF", xlabel="Image-space frequency (lp/mm)", ylabel="Modulation", ylim=(0, 1.05))
    mtf.grid(alpha=0.2)

    peak = metrics["sampled_strehl"]
    dx, dy = grid.x_um[1] - grid.x_um[0], grid.y_um[1] - grid.y_um[0]
    extent = (grid.x_um[0] - dx / 2, grid.x_um[-1] + dx / 2, grid.y_um[0] - dy / 2, grid.y_um[-1] + dy / 2)
    heatmap = psf.imshow([[value / peak for value in row] for row in grid.intensity], origin="lower",
                         extent=extent, cmap="viridis", norm=LogNorm(vmin=1e-4, vmax=1), interpolation="nearest")
    if metrics["psf_r80_inside_window"]:
        center = (metrics["psf_centroid_x_um"], metrics["psf_centroid_y_um"])
        psf.add_patch(Circle(center, metrics["psf_r80_um"], fill=False, color="white", linewidth=1.0))
    psf.set(title=f'FFT PSF, sampled R80 {metrics["psf_r80_um"]:.2f} µm',
            xlabel="Image X (µm)", ylabel="Image Y (µm)")
    fig.colorbar(heatmap, ax=psf, label="Intensity relative to peak", shrink=0.8)
    fig.savefig(path, dpi=170)


def _setup_issue(session) -> str:
    if bool(session.system_data.Aperture.AFocalImageSpace):
        return "FFT image-quality limits require focal image space."
    if str(session.system_data.Units.MTFUnits) != "CyclesPerMillimeter":
        return "Set OpticStudio MTF Units to cycles per millimetre for image-space frequency targets."
    return ""


@dataclass(frozen=True)
class ImageQualityPlan:
    sampling: int
    frequencies: tuple[float, ...]
    targets: dict[float, float]
    max_r80_um: float | None
    min_strehl: float | None
    pixel_pitch_um: float | None
    nyquist_lp_mm: float | None

    @property
    def has_limits(self) -> bool:
        return bool(self.targets) or self.max_r80_um is not None or self.min_strehl is not None


def prepare_image_quality(*, sampling: int = 64, frequencies=DEFAULT_FREQUENCIES, mtf_targets=(),
                          max_r80_um=None, min_strehl=None, pixel_pitch_um=None,
                          min_nyquist_mtf=None) -> ImageQualityPlan:
    """Validate diffraction settings without connecting to OpticStudio."""
    if sampling not in SAMPLINGS:
        raise ValueError(f"Choose FFT sampling from {', '.join(map(str, SAMPLINGS))}.")
    pitch = None if pixel_pitch_um is None else _num("Detector pixel pitch (µm)", pixel_pitch_um, positive=True)
    nyquist = None if pitch is None else _frequency(500.0 / pitch)
    if min_nyquist_mtf is not None and nyquist is None:
        raise ValueError("A minimum Nyquist MTF requires a detector pixel pitch.")
    requirements = list(mtf_targets)
    if min_nyquist_mtf is not None:
        requirements.append((nyquist, min_nyquist_mtf))
    targets = _targets(requirements)
    frequencies = {_frequency(value) for value in frequencies} | targets.keys()
    if nyquist is not None:
        frequencies.add(nyquist)
    r80_limit = None if max_r80_um is None else _num("Maximum sampled R80 (µm)", max_r80_um, positive=True)
    strehl_limit = None if min_strehl is None else _unit_fraction("Minimum sampled Strehl", min_strehl)
    if not frequencies:
        raise ValueError("Supply at least one frequency for the MTF report.")
    return ImageQualityPlan(sampling, tuple(sorted(frequencies)), targets, r80_limit, strehl_limit, pitch, nyquist)


def export_image_quality(session, source: dict, plan: ImageQualityPlan, output: Path, *,
                         configuration: int | None = None, field: int | None = None, wave: int | None = None,
                         save_psf: bool = False, plot: bool = False, debug: bool = False) -> int:
    """Write the diffraction results for a connected sequential system."""
    raw_output = output / "psf" if save_psf else None
    summaries, samples, curves = [], [], []
    largest = None
    mce = session.oss.MCE
    numbers = (configuration,) if configuration is not None else range(1, int(mce.NumberOfConfigurations) + 1)
    with preserve_configuration(mce):
        for number in numbers:
            select_configuration(mce, number)
            unsupported = _setup_issue(session)
            for case, _ in trace_cases(session, field, wave):
                print(f'FFT analyses for configuration {number}, field {case["field"]}, wave {case["wavelength"]}', flush=True)
                curve, grid = None, None
                metrics = dict.fromkeys((*PSF_COLUMNS, "psf_grid_file"))
                errors, notes = [], []
                if unsupported:
                    errors.append(unsupported)
                else:
                    try:
                        curve, notes_mtf = _measure_mtf(session.oss, case, plan.sampling)
                        if notes_mtf:
                            notes.append(f"MTF {notes_mtf}")
                    except Exception as exc:
                        if debug:
                            raise
                        errors.append(f"MTF {exc}")
                    try:
                        grid, metrics, notes_psf = _measure_psf(session.oss, case, plan.sampling, raw_output)
                        if notes_psf:
                            notes.append(f"PSF {notes_psf}")
                        errors.extend(_check_psf(metrics, plan.max_r80_um, plan.min_strehl))
                    except Exception as exc:
                        if debug:
                            raise
                        errors.append(f"PSF {exc}")

                case_samples = _sample_mtf(curve, case, plan.frequencies, plan.targets)
                for point in case_samples:
                    if point["required_mtf"] is not None and point["status"] != "PASS":
                        frequency = point["frequency_lp_mm"]
                        issue = "below target" if point["status"] == "FAIL" else "unavailable"
                        errors.append(f"MTF at {frequency:g} lp/mm {issue}.")
                samples.extend(case_samples)
                t50, s50 = (None, None) if curve is None else curve.half_contrast_frequencies()
                if curve is not None:
                    identity = {key: case[key] for key in CURVE_CASE}
                    curves.extend(dict(identity, frequency_lp_mm=f, tangential_mtf=t, sagittal_mtf=s)
                                  for f, t, s in zip(curve.frequency, curve.tangential, curve.sagittal))
                status = "FAIL" if errors else "PASS" if plan.has_limits else "MEASURED"
                summaries.append(dict(case, lens=source["file"], unsaved_source_edits=source["modified"],
                                      fft_sampling=plan.sampling, mtf50_tangential_lp_mm=t50, mtf50_sagittal_lp_mm=s50,
                                      **metrics, max_r80_um=plan.max_r80_um, min_strehl=plan.min_strehl,
                                      detector_pixel_pitch_um=plan.pixel_pitch_um, detector_nyquist_lp_mm=plan.nyquist_lp_mm,
                                      status=status, issues=" | ".join(errors), native_messages=" | ".join(notes)))
                if plot and grid is not None and (largest is None or metrics["psf_r80_um"] > largest[3]["psf_r80_um"]):
                    largest = case, curve, grid, metrics, case_samples

    if not summaries:
        raise RuntimeError("The lens returned no configurations, fields or wavelengths to measure.")
    write_rows(output / "image_quality.csv", summaries)
    write_rows(output / "mtf_samples.csv", samples)
    write_rows(output / "mtf_curves.csv", curves, columns=CURVE_COLUMNS)
    print(f"Saved {len(summaries)} image-quality cases to {output}.")
    failures = sum(row["status"] == "FAIL" for row in summaries)
    if failures:
        print(f"{failures} case(s) failed. See the issues column in image_quality.csv.")
    if plot and largest is not None:
        path = output / "largest_psf.png"
        _plot_report(path, *largest)
        print(f"Saved {path}.")
    elif plot:
        print("OpticStudio returned no usable PSF grid for the plot.")
    return int(bool(failures))


def image_quality(*, lens: Path | None = None, configuration: int | None = None,
                  field: int | None = None, wave: int | None = None, sampling: int = 64,
                  frequencies=DEFAULT_FREQUENCIES, mtf_targets=(), max_r80_um: float | None = None,
                  min_strehl: float | None = None, pixel_pitch_um: float | None = None,
                  min_nyquist_mtf: float | None = None, output: Path = PROJECT_ROOT / "output" / "image_quality",
                  save_psf: bool = False, plot: bool = False, debug: bool = False) -> int:
    """Export monochromatic native MTF and PSF results for the selected ray cases."""
    plan = prepare_image_quality(sampling=sampling, frequencies=frequencies, mtf_targets=mtf_targets,
                                 max_r80_um=max_r80_um, min_strehl=min_strehl, pixel_pitch_um=pixel_pitch_um,
                                 min_nyquist_mtf=min_nyquist_mtf)
    with read_lens(lens, isolate=True) as (session, source):
        return export_image_quality(session, source, plan, Path(output), configuration=configuration,
                                    field=field, wave=wave, save_psf=save_psf, plot=plot, debug=debug)
