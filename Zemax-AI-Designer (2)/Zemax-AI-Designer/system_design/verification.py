"""Build or open a sequential lens and verify a declarative job in one session."""

from __future__ import annotations

import csv
import hashlib
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import mkdtemp

from system_design.configurations import preserve_configuration, select_configuration
from system_design.design import PROJECT_ROOT, CheckedDesign, validate
from system_design.design_sources import NONSEQUENTIAL_PATHS, examples, load_design
from system_design.image_quality import ImageQualityPlan, export_image_quality, prepare_image_quality
from system_design.inspection import write_json
from system_design.lens_builder import write_prescription
from system_design.recipes import json_number, read_json_object
from system_design.report import CASE_COLUMNS, export_report
from system_design.review import AnalysisLimits, read_measurements, review_analysis
from system_design.session import ZemaxSession
from system_design.settings import apply_system_settings

JOB_KEYS = {"version", "model", "pupil_grid", "path", "coverage", "ray_limits", "image_quality"}
RAY_LIMITS = ("max_rms_um", "min_pass_fraction", "min_opl_mm", "max_opl_mm")
COVERAGE = ("min_configurations", "min_fields", "min_wavelengths")


@dataclass(frozen=True)
class VerificationJob:
    path: Path
    model: str
    pupil_grid: int
    first: int | str | None
    last: int | str | None
    coverage: dict[str, int]
    ray_limits: AnalysisLimits
    image_quality: ImageQualityPlan | None
    specification: dict


def _checked_object(value, description: str, allowed) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{description} must be a JSON object.")
    unknown = value.keys() - set(allowed)
    if unknown:
        raise ValueError(f"Unknown keys in {description}: {', '.join(sorted(unknown))}.")
    return value


def _positive_integer(value, name: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer.")
    return value


def _endpoint(value, name: str) -> int | str | None:
    if value is None:
        return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return _positive_integer(value, f"{name} surface number")


def _quality_plan(value) -> ImageQualityPlan | None:
    if value is None:
        return None
    limits = ("max_r80_um", "min_strehl", "pixel_pitch_um", "min_nyquist_mtf")
    spec = _checked_object(value, "image_quality", {"sampling", "frequencies_lp_mm", "mtf_targets", *limits})
    options = {key: json_number(spec[key], key) for key in limits if key in spec}
    if "sampling" in spec:
        options["sampling"] = _positive_integer(spec["sampling"], "sampling")
    if "frequencies_lp_mm" in spec:
        frequencies = spec["frequencies_lp_mm"]
        if not isinstance(frequencies, list):
            raise ValueError("frequencies_lp_mm must be an array of frequencies.")
        options["frequencies"] = [json_number(f, "frequency") for f in frequencies]
    if "mtf_targets" in spec:
        targets = spec["mtf_targets"]
        if not isinstance(targets, list) or any(not isinstance(pair, list) or len(pair) != 2 for pair in targets):
            raise ValueError("mtf_targets must be an array of [frequency_lp_mm, minimum_mtf] pairs.")
        options["mtf_targets"] = [(json_number(f, "target frequency"), json_number(m, "minimum MTF"))
                                  for f, m in targets]
    return prepare_image_quality(**options)


def load_job(path: Path) -> VerificationJob:
    """Validate version 1 job settings without starting OpticStudio."""
    path = Path(path).expanduser().resolve()
    spec = _checked_object(read_json_object(path, "A verification job"), "job", JOB_KEYS)
    if type(spec.get("version")) is not int or spec["version"] != 1:
        raise ValueError("Set verification job version to 1.")
    model = spec.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("Give a model as an example name, JSON recipe, or saved .zmx/.zos lens.")
    pupil = _positive_integer(spec.get("pupil_grid", 11), "pupil_grid")
    if pupil < 3 or pupil % 2 == 0:
        raise ValueError("Use an odd pupil grid size of at least 3.")
    limits = _checked_object(spec.get("ray_limits", {}), "ray_limits", RAY_LIMITS)
    rays = AnalysisLimits(**{key: json_number(value, key) for key, value in limits.items()})
    rays.validate(False)
    minimums = _checked_object(spec.get("coverage", {}), "coverage", COVERAGE)
    coverage = {key: _positive_integer(minimums.get(key, 1), key) for key in COVERAGE}
    path_spec = _checked_object(spec.get("path", {}), "path", ("from", "to"))
    return VerificationJob(path, model.strip(), pupil, _endpoint(path_spec.get("from"), "Start"),
                           _endpoint(path_spec.get("to"), "End"), coverage, rays,
                           _quality_plan(spec.get("image_quality")), spec)


def _model_source(job: VerificationJob, candidate: Path | None) -> tuple[Path, CheckedDesign | None]:
    path = Path(candidate if candidate is not None else job.model).expanduser()
    if candidate is None and path.suffix.lower() not in (".json", ".zmx", ".zos"):
        example = next((file for name, file in examples().items() if name.casefold() == job.model.casefold()), None)
        if example is None:
            raise ValueError(f"Unknown model {job.model!r}. Use an example name, JSON recipe, or saved lens filename.")
        if example in NONSEQUENTIAL_PATHS:
            raise ValueError("Verification jobs require a sequential model.")
        return example, validate(load_design(example))
    suffix = path.suffix.lower()
    allowed = (".zmx", ".zos") if candidate is not None else (".json", ".zmx", ".zos")
    if suffix not in allowed:
        raise ValueError("--lens requires a saved .zmx or .zos lens.")
    if candidate is None:
        path = job.path.parent / path
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Model file not found: {path}.")
    return path, validate(load_design(path)) if suffix == ".json" else None


def _check_prescription(job: VerificationJob, design: CheckedDesign) -> None:
    names = {name.strip().casefold(): index for name, index in design.prescription.names.items()}
    image = len(design.prescription.rows) + 1
    indices = []
    for target, default in ((job.first, 1), (job.last, image)):
        index = default if target is None else target
        if isinstance(index, str):
            index = int(index) if index.isdecimal() else names.get(index.casefold())
        if index is None or not 1 <= index <= image:
            raise ValueError(f"Path surface {target!r} does not exist in the prescription.")
        indices.append(index)
    if indices[0] >= indices[1]:
        raise ValueError("The path must start before its end surface.")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _run_folder(job: VerificationJob, output: Path | None) -> Path:
    if output is not None:
        output = Path(output).expanduser().resolve()
        try:
            output.mkdir(parents=True)
        except FileExistsError as exc:
            raise FileExistsError(f"Choose a new verification output folder. Already exists: {output}") from exc
        return output
    root = PROJECT_ROOT / "output" / "verification"
    root.mkdir(parents=True, exist_ok=True)
    return Path(mkdtemp(prefix=f"{job.path.stem}-", dir=root))


def _coverage(session, minimums: dict[str, int]) -> tuple[dict, set[tuple[int, int, int]]]:
    mce = session.oss.MCE
    n_configurations = int(mce.NumberOfConfigurations)
    issues = []
    if n_configurations < minimums["min_configurations"]:
        issues.append(f'Found {n_configurations} configuration(s). Need {minimums["min_configurations"]}.')
    counts, expected = [], set()
    with preserve_configuration(mce):
        for number in range(1, n_configurations + 1):
            select_configuration(mce, number)
            data = session.system_data
            n_fields = int(data.Fields.NumberOfFields)
            n_waves = int(data.Wavelengths.NumberOfWavelengths)
            counts.append(dict(configuration=number, fields=n_fields, wavelengths=n_waves))
            for label, found in (("fields", n_fields), ("wavelengths", n_waves)):
                minimum = minimums[f"min_{label}"]
                if found < minimum:
                    issues.append(f"Configuration {number} has {found} {label}. Need {minimum}.")
            expected.update((number, field, wave) for field in range(1, n_fields + 1)
                            for wave in range(1, n_waves + 1))
    return dict(status="FAIL" if issues else "PASS", configurations=counts, issues=issues), expected


def _case_results(path: Path, expected: set, has_limits: bool) -> dict:
    seen, failures = set(), []
    with path.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            key = tuple(int(row[name]) for name in CASE_COLUMNS)
            if key in seen or row["status"] not in ("FAIL", "PASS", "MEASURED"):
                raise RuntimeError(f"Invalid result for case {key} in {path.name}.")
            seen.add(key)
            if row["status"] == "FAIL":
                failures.append(dict(zip(CASE_COLUMNS, key), issues=row["issues"]))
    if not seen or seen != expected:
        raise RuntimeError(f"{path.name} has {len(expected - seen)} missing and {len(seen - expected)} extra cases.")
    status = "FAIL" if failures else "PASS" if has_limits else "MEASURED"
    return dict(status=status, measured_cases=len(seen), failed_cases=failures, report=path.name)


def _check_rays(session, job: VerificationJob, output: Path, expected: set, has_limits: bool) -> dict:
    export_report(session, output, first=job.first, last=job.last, samples_across=job.pupil_grid,
                  all_configurations=True)
    measurement, review = output / "spot_and_path.csv", output / "ray_review.csv"
    review_analysis(measurement, review, limits=job.ray_limits)
    result = _case_results(review, expected, has_limits)
    rows = read_measurements(measurement).values()
    spots = [row["spot_rms_um"] for row in rows if row["valid_rays"] >= 2 and row["spot_rms_um"] is not None]
    paths = [row["optical_path_mm"] for row in rows if row["optical_path_mm"] is not None]
    result.update(worst_rms_um=max(spots, default=None),
                  lowest_pupil_pass_fraction=min(row["pupil_pass_fraction"] for row in rows),
                  measured_opl_range_mm=[min(paths), max(paths)] if paths else None)
    return result


def _check_diffraction(session, job: VerificationJob, output: Path, model: Path, expected: set, debug: bool) -> dict:
    plan = job.image_quality
    export_image_quality(session, {"file": str(model), "modified": False}, plan, output, debug=debug)
    return _case_results(output / "image_quality.csv", expected, plan.has_limits)


def _checked_action(checks: dict, name: str, action, *, debug: bool) -> None:
    try:
        checks[name] = action()
    except Exception as exc:
        checks[name] = {"status": "ERROR", "issues": [str(exc) or type(exc).__name__]}
        if debug:
            raise


def verify(job_path: Path, *, lens: Path | None = None, output: Path | None = None,
           check_only: bool = False, debug: bool = False) -> int:
    """Run the same job against a prescription or a saved, edited lens."""
    job = load_job(job_path)
    source, design = _model_source(job, lens)
    if design is not None:
        _check_prescription(job, design)
    if check_only:
        print(f"Job is valid. Input {source}")
        metrics = "spots, chief-ray optical path and FFT MTF/PSF" if job.image_quality else "spots and chief-ray optical path"
        print(f"Plan to measure {metrics} in every case.")
        return 0

    job_hash, source_hash = _sha256(job.path), _sha256(source)
    folder = _run_folder(job, output)
    model = folder / ("model.zmx" if design is not None else f"model{source.suffix.lower()}")
    limits = {key: getattr(job.ray_limits, key) for key in RAY_LIMITS if getattr(job.ray_limits, key) is not None}
    checks = {name: {"status": "PENDING"} for name in ("model", "coverage", "rays")}
    if job.image_quality is not None:
        checks["image_quality"] = {"status": "PENDING"}
    result = {
        "version": 1,
        "input": {"job": str(job.path), "job_sha256": job_hash, "model": str(source), "model_sha256": source_hash},
        "requirements": {"pupil_grid": job.pupil_grid, "path": {"from": job.first, "to": job.last},
                         "coverage": job.coverage, "ray_limits": limits,
                         "image_quality": asdict(job.image_quality) if job.image_quality else None},
        "checks": checks,
    }
    stage = "model"
    try:
        with ZemaxSession("standalone") as session:
            if design is None:
                session.load(source)
                if session.oss.Mode != "Sequential":
                    raise ValueError("Verification jobs require a sequential model.")
            else:
                write_prescription(session, design.prescription)
                apply_system_settings(session, design)
            session.oss.update_status()
            session.save(model)
            checks["model"] = {"status": "SAVED", "file": model.name, "sha256": _sha256(model)}
            write_json(folder / "recheck.json", dict(job.specification, model=model.name))
            stage = "coverage"
            checks["coverage"], expected = _coverage(session, job.coverage)
            stage = "session"
            _checked_action(checks, "rays", lambda: _check_rays(session, job, folder, expected, bool(limits)), debug=debug)
            if job.image_quality is not None:
                _checked_action(checks, "image_quality",
                                lambda: _check_diffraction(session, job, folder, model, expected, debug), debug=debug)
    except Exception as exc:
        if debug and any(check["status"] == "ERROR" for check in checks.values()):
            raise
        checks[stage] = {"status": "ERROR", "issues": [str(exc) or type(exc).__name__]}
        if debug:
            raise
    finally:
        states = {check["status"] for check in checks.values()}
        has_limits = bool(limits) or (job.image_quality is not None and job.image_quality.has_limits)
        result["status"] = ("ERROR" if states & {"ERROR", "PENDING"} else "FAIL" if "FAIL" in states
                            else "PASS" if has_limits else "MEASURED")
        result["files"] = sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file())
        report = folder / "verification.json"
        write_json(report, result)
        print(f'{result["status"]} — {report}')
        for name, check in checks.items():
            if check.get("issues"):
                print(f'  {name} — {check["issues"][0]}')
    return int(result["status"] in ("FAIL", "ERROR"))
