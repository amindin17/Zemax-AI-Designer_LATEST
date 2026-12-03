"""Offline checks of the native diffraction data shape and report workflow."""

import csv
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace as Record
from unittest.mock import Mock, patch

from system_design.__main__ import main
from system_design.diffraction import mtf_curve, psf_grid, psf_metrics


class Table:
    """The DataFrame interface used by the diffraction parsers."""

    def __init__(self, index, columns, rows):
        self.index, self.columns, self.rows = index, columns, rows

    def itertuples(self, *, index, name):
        assert index is False and name is None
        return iter(self.rows)


def curves(sagittal_at_50=0.6):
    return Table([0.0, 50.0, 100.0], [("Field: 0,0000 (deg)", "Sagittal"), ("Field: 0,0000 (deg)", "Tangential")],
                 [(1.0, 1.0), (sagittal_at_50, 0.7), (0.2, 0.4)])


def intensity():
    return Table([-1, 0, 1], [-1, 0, 1], [(0.0, 0.1, 0.0), (0.1, 0.4, 0.1), (0.0, 0.1, 0.0)])


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


class DiffractionMeasurementTests(unittest.TestCase):
    def test_mtf_preserves_the_two_directions_and_interpolates_inside_the_domain(self):
        curve = mtf_curve(curves())
        tangential, sagittal = curve.at(75.0)
        self.assertAlmostEqual(tangential, 0.55)
        self.assertAlmostEqual(sagittal, 0.4)
        self.assertEqual(curve.at(100.0), (0.4, 0.2))
        self.assertIsNone(curve.at(110.0))
        t50, s50 = curve.half_contrast_frequencies()
        self.assertAlmostEqual(t50, 83.33333333333333)
        self.assertAlmostEqual(s50, 62.5)

    def test_psf_radii_use_native_pixel_coordinates_and_linear_weights(self):
        result = psf_metrics(psf_grid(intensity()))
        self.assertAlmostEqual(result["psf_r50_um"], 0.0)
        self.assertAlmostEqual(result["psf_r80_um"], 1.0)
        self.assertAlmostEqual(result["psf_border_energy_fraction"], 0.5)
        self.assertAlmostEqual(result["sampled_strehl"], 0.4)
        self.assertTrue(result["psf_r80_inside_window"])

    def test_psf_flags_a_radius_that_extends_to_the_grid_boundary(self):
        corner = Table([-1, 0, 1], [-1, 0, 1], [(1, 0, 0), (0, 0, 0), (0, 0, 0.5)])
        result = psf_metrics(psf_grid(corner))
        self.assertFalse(result["psf_r80_inside_window"])
        self.assertEqual(result["psf_border_energy_fraction"], 1.0)

    def test_psf_rejects_an_irregular_grid(self):
        data = intensity()
        data.columns = [-1, 0, 2]
        with self.assertRaisesRegex(ValueError, "uniform"):
            psf_metrics(psf_grid(data))


class ImageQualityCommandTests(unittest.TestCase):
    def setUp(self):
        self.mce = Record(NumberOfConfigurations=2, CurrentConfiguration=2)
        self.mce.SetCurrentConfiguration = lambda number: setattr(self.mce, "CurrentConfiguration", number)
        data = Record(Aperture=Record(AFocalImageSpace=False), Units=Record(MTFUnits="CyclesPerMillimeter"),
                      Fields=Record(NumberOfFields=2, GetFieldType=lambda: "Angle",
                                    GetField=lambda number: Record(X=0.0, Y=number - 1.0)),
                      Wavelengths=Record(NumberOfWavelengths=1, GetWavelength=lambda _: Record(Wavelength=0.5876)))
        self.session = Record(oss=Record(MCE=self.mce), system_data=data)
        self.mtf = Mock(side_effect=lambda **kwargs: Record(run=lambda _: self.mtf_result(kwargs)))
        self.psf = Mock(return_value=Record(run=lambda _: Record(data=intensity(), messages=[],
                                                                 to_json=lambda: '{"native": "PSF"}')))
        self.alias_configuration = None

    def mtf_result(self, settings):
        number = self.mce.CurrentConfiguration
        data = curves(0.2 if number == 2 and settings["field"] == 2 else 0.6)
        messages = [Record(Message="Wavefront aliasing detected")] if number == self.alias_configuration else []
        return Record(data=data, messages=messages)

    def command(self, expected_status, *arguments):
        captured = io.StringIO()
        with patch("system_design.image_quality.read_lens") as read, patch.dict(sys.modules, {
            "zospy.analyses.mtf": Record(FFTMTF=self.mtf), "zospy.analyses.psf": Record(FFTPSF=self.psf),
        }), redirect_stdout(captured), redirect_stderr(captured):
            read.return_value.__enter__.return_value = self.session, {"file": "relay.zmx", "modified": True}
            status = main(["image-quality", *map(str, arguments)])
        self.assertEqual(status, expected_status, captured.getvalue())
        read.assert_called_once_with(None, isolate=True)
        self.assertEqual(self.mce.CurrentConfiguration, 2)

    def test_quality_reports_all_cases_and_rejects_the_lower_mtf_direction(self):
        with tempfile.TemporaryDirectory() as work:
            report = Path(work)
            self.command(1, "--output-dir", work, "--frequency", 110, "--mtf-target", "50=0.30",
                         "--max-r80-um", 1.1, "--min-strehl", 0.4, "--save-psf")
            summaries = read_csv(report / "image_quality.csv")
            samples = read_csv(report / "mtf_samples.csv")
            self.assertEqual([row["status"] for row in summaries], ["PASS", "PASS", "PASS", "FAIL"])
            self.assertIn("50 lp/mm below target", summaries[-1]["issues"])
            point = next(row for row in samples if row["configuration"] == "2" and row["field"] == "2"
                         and row["frequency_lp_mm"] == "50.0")
            self.assertEqual((point["lower_mtf"], point["tangential_mtf"], point["status"]), ("0.2", "0.7", "FAIL"))
            self.assertEqual(sum(row["status"] == "UNAVAILABLE" for row in samples), 4)
            self.assertEqual(len(read_csv(report / "mtf_curves.csv")), 12)
            self.assertEqual(len(list((report / "psf").glob("*.json"))), 4)
            self.assertTrue((report / summaries[-1]["psf_grid_file"]).is_file())
        self.mtf.assert_any_call(field=2, wavelength=1, sampling=64, mtf_type="Modulation", show_diffraction_limit=False)
        self.psf.assert_any_call(field=2, wavelength=1, sampling=64, display=128, psf_type="Linear", normalize=False)

    def test_native_aliasing_does_not_hide_other_cases_or_their_psf(self):
        self.alias_configuration = 1
        with tempfile.TemporaryDirectory() as work:
            report = Path(work)
            self.command(1, "--output-dir", work, "--field", 1, "--mtf-target", "50=0.30")
            a, b = read_csv(report / "image_quality.csv")
            self.assertIn("aliasing", a["issues"])
            self.assertEqual(a["sampled_strehl"], "0.4")
            self.assertEqual(b["status"], "PASS")
            self.assertEqual(len(read_csv(report / "mtf_curves.csv")), 3)

    def test_angular_frequency_settings_never_pass_as_image_space_mtf(self):
        self.session.system_data.Units.MTFUnits = "CyclesPerMilliradian"
        with tempfile.TemporaryDirectory() as work:
            report = Path(work)
            self.command(1, "--output-dir", work, "--configuration", 1, "--field", 1)
            one, = read_csv(report / "image_quality.csv")
            self.assertIn("cycles per millimetre", one["issues"])
            self.assertEqual(read_csv(report / "mtf_curves.csv"), [])
        self.mtf.assert_not_called()
        self.psf.assert_not_called()

    def test_detector_pitch_adds_a_nyquist_frequency_and_applies_its_target(self):
        with tempfile.TemporaryDirectory() as work:
            report = Path(work)
            self.command(0, "--output-dir", work, "--configuration", 1, "--field", 1, "--frequency", 25,
                         "--pixel-pitch-um", 10, "--min-nyquist-mtf", 0.5)
            one, = read_csv(report / "image_quality.csv")
            self.assertEqual(one["detector_nyquist_lp_mm"], "50.0")
            _, nyquist = read_csv(report / "mtf_samples.csv")
            self.assertEqual((nyquist["frequency_lp_mm"], nyquist["required_mtf"], nyquist["status"]),
                             ("50.0", "0.5", "PASS"))
