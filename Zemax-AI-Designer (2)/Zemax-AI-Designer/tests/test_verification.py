"""Check job validation, evidence, and acceptance logic without OpticStudio."""

import hashlib
import io
import json
import shutil
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace as Record
from unittest.mock import Mock, patch

from system_design.__main__ import main
from system_design.analysis import TracedRay
from system_design.design import PROJECT_ROOT
from system_design.diffraction import MTFCurve, PSFGrid, psf_metrics
from system_design.report import write_rows
from system_design.review import AnalysisLimits, measurement_issues

SAMPLE_JOB = PROJECT_ROOT / "docs" / "relay_4f_verification.json"


def make_job(folder, **changes):
    spec = json.loads(SAMPLE_JOB.read_text(encoding="utf-8"))
    spec["coverage"] = {"min_configurations": 2, "min_fields": 2}
    spec.update(changes)
    path = folder / "verify.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def run_command(*arguments):
    stdout = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stdout):
        status = main(["verify", *map(str, arguments)])
    return status, stdout.getvalue()


def make_session(fields=2):
    mce = Record(NumberOfConfigurations=2, CurrentConfiguration=2)
    mce.SetCurrentConfiguration = lambda number: setattr(mce, "CurrentConfiguration", number)
    names = ("object", "aperture stop", "Fourier plane", "image")
    lde = Record(NumberOfSurfaces=len(names), GetSurfaceAt=lambda i: Record(Comment=names[i]))
    data = Record(
        Aperture=Record(AFocalImageSpace=False), Units=Record(LensUnits="Millimeters", MTFUnits="CyclesPerMillimeter"),
        Fields=Record(NumberOfFields=fields, GetFieldType=lambda: "ObjectHeight",
                      GetField=lambda i: Record(X=0.0, Y=float(i - 1))),
        Wavelengths=Record(NumberOfWavelengths=1, GetWavelength=lambda _: Record(Wavelength=0.532)),
    )
    return Record(oss=Record(MCE=mce, Mode="Sequential", update_status=Mock()), lde=lde, system_data=data,
                  save=Mock(side_effect=lambda path: Path(path).write_bytes(b"saved lens copy")), load=Mock())


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.job = make_job(self.folder)
        self.session = make_session()
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        self.connect = self.context.enter_context(patch("system_design.verification.ZemaxSession"))
        self.connect.return_value.__enter__.return_value = self.session
        self.build = self.context.enter_context(patch("system_design.verification.write_prescription"))
        self.settings = self.context.enter_context(patch("system_design.verification.apply_system_settings"))
        self.context.enter_context(patch("system_design.report.trace_normalized_rays", side_effect=self.trace))
        self.chief = self.context.enter_context(patch("system_design.report.chief_path", return_value=(81.64, 84.24)))
        curve = MTFCurve((0.0, 50.0, 100.0), (1.0, 0.7, 0.4), (1.0, 0.6, 0.3))
        grid = PSFGrid((-1.0, 0.0, 1.0), (-1.0, 0.0, 1.0), ((0.0, 0.1, 0.0), (0.1, 0.8, 0.1), (0.0, 0.1, 0.0)))
        self.context.enter_context(patch("system_design.image_quality._measure_mtf", return_value=(curve, "")))
        self.context.enter_context(patch("system_design.image_quality._measure_psf", return_value=(grid, psf_metrics(grid), "")))

    @staticmethod
    def trace(session, surface, pupil, wavelength, *, field):
        return [TracedRay(0, 0, 0.01*x, 0.01*y, 0.0, 0.0, 1.0) for x, y in pupil]

    def test_sample_job_validates_without_opening_opticstudio(self):
        out = self.folder / "offline"
        status, text = run_command(SAMPLE_JOB, "--check", "--output-dir", out)
        self.assertEqual(status, 0, text)
        self.assertIn("Job is valid", text)
        self.assertFalse(out.exists())
        self.connect.assert_not_called()

    def test_job_resolves_a_json_recipe_relative_to_its_own_folder(self):
        recipe = self.folder / "relay.json"
        shutil.copyfile(PROJECT_ROOT / "my_designs" / "broadband_singlet_relay.json", recipe)
        self.job.write_text(json.dumps({"version": 1, "model": recipe.name}), encoding="utf-8")
        status, text = run_command(self.job, "--check")
        self.assertEqual(status, 0, text)
        self.assertIn(str(recipe), text)
        self.connect.assert_not_called()

    def test_offline_validation_catches_a_misspelt_aperture_plane_and_bad_mtf_target(self):
        wrong_plane = make_job(self.folder, path={"from": "Forier plane"})
        status, text = run_command(wrong_plane, "--check")
        self.assertEqual(status, 1)
        self.assertIn("does not exist in the prescription", text)
        wrong_target = make_job(self.folder, image_quality={"mtf_targets": [[50, 1.2]]})
        status, text = run_command(wrong_target, "--check")
        self.assertEqual(status, 1)
        self.assertIn("Minimum MTF must be from 0 to 1", text)
        self.connect.assert_not_called()

    def test_build_checks_all_cases_in_one_connection_and_packages_the_recheck(self):
        out = self.folder / "first_run"
        status, text = run_command(self.job, "--output-dir", out)
        self.assertEqual(status, 0, text)
        self.connect.assert_called_once_with("standalone")
        self.build.assert_called_once()
        self.settings.assert_called_once()
        self.session.save.assert_called_once_with(out / "model.zmx")
        self.assertEqual(self.session.oss.MCE.CurrentConfiguration, 2)
        result = json.loads((out / "verification.json").read_text())
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["checks"]["rays"]["measured_cases"], 4)
        self.assertEqual(result["checks"]["rays"]["measured_opl_range_mm"], [84.24, 84.24])
        self.assertEqual(result["checks"]["image_quality"]["measured_cases"], 4)
        self.assertEqual(result["checks"]["model"]["sha256"], hashlib.sha256(b"saved lens copy").hexdigest())
        for filename in ("spot_and_path.csv", "image_quality.csv", "ray_review.csv", "recheck.json", "model.zmx"):
            self.assertIn(filename, result["files"])
        saved_job = json.loads((out / "recheck.json").read_text())
        self.assertEqual(saved_job["model"], "model.zmx")
        self.assertEqual(saved_job["ray_limits"], json.loads(self.job.read_text())["ray_limits"])
        status, text = run_command(out / "recheck.json", "--check")
        self.assertEqual(status, 0, text)
        self.assertIn(str(out / "model.zmx"), text)
        self.connect.assert_called_once()

    def test_edited_lens_is_preserved_and_failed_coverage_and_opl_are_reported(self):
        self.session.system_data.Fields.NumberOfFields = 1
        self.chief.return_value = (80.0, 82.0)
        edited = self.folder / "edited.zos"
        edited.write_bytes(b"original edited lens")
        out = self.folder / "review"
        status, text = run_command(self.job, "--lens", edited, "--output-dir", out)
        self.assertEqual(status, 1, text)
        self.session.load.assert_called_once_with(edited)
        self.build.assert_not_called()
        self.assertEqual(edited.read_bytes(), b"original edited lens")
        result = json.loads((out / "verification.json").read_text())
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["checks"]["coverage"]["status"], "FAIL")
        self.assertEqual(result["checks"]["rays"]["failed_cases"][0]["issues"], "chief-ray OPL below minimum")
        self.assertEqual(result["checks"]["image_quality"]["status"], "PASS")
        self.assertEqual(result["checks"]["model"]["file"], "model.zos")

    def test_ray_failure_preserves_the_independent_image_quality_report(self):
        out = self.folder / "recovered"
        with patch("system_design.verification.export_report", side_effect=RuntimeError("Ray trace tool unavailable")):
            status, text = run_command(self.job, "--output-dir", out)
        self.assertEqual(status, 1, text)
        result = json.loads((out / "verification.json").read_text())
        self.assertEqual(result["status"], "ERROR")
        self.assertEqual(result["checks"]["rays"]["issues"], ["Ray trace tool unavailable"])
        self.assertEqual(result["checks"]["image_quality"]["status"], "PASS")
        self.assertTrue((out / "image_quality.csv").is_file())

    def test_a_partial_case_report_cannot_pass_as_complete(self):
        out = self.folder / "partial"

        def incomplete(session, source, plan, output, *, debug):
            write_rows(output / "image_quality.csv", [dict(configuration=1, field=1, wavelength=1, status="PASS", issues="")])

        with patch("system_design.verification.export_image_quality", side_effect=incomplete):
            status, text = run_command(self.job, "--output-dir", out)
        self.assertEqual(status, 1, text)
        result = json.loads((out / "verification.json").read_text())
        self.assertIn("3 missing and 0 extra cases", result["checks"]["image_quality"]["issues"][0])

    def test_existing_output_is_preserved(self):
        out = self.folder / "done"
        out.mkdir()
        earlier = out / "verification.json"
        earlier.write_text("previous result")
        status, text = run_command(self.job, "--output-dir", out)
        self.assertEqual(status, 1)
        self.assertIn("Already exists", text)
        self.assertEqual(earlier.read_text(), "previous result")
        self.connect.assert_not_called()

    def test_unavailable_chief_path_fails_an_absolute_opl_requirement(self):
        row = dict(spot_rms_um=20.0, valid_rays=10, pupil_pass_fraction=1.0)
        self.assertEqual(measurement_issues(row, AnalysisLimits(max_opl_mm=20.0)), ["chief-ray OPL unavailable"])
