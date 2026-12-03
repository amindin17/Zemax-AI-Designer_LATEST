"""Exercise the commands colleagues use without opening OpticStudio."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from system_design.__main__ import main
from system_design.design import PROJECT_ROOT


class CommandLineTests(unittest.TestCase):
    def command(self, *arguments, expected_status=0):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            status = main(list(arguments))
        self.assertEqual(status, expected_status, errors.getvalue())
        return output.getvalue(), errors.getvalue()

    def test_list_and_check_include_both_opticstudio_modes(self):
        listing, _ = self.command("list")
        preview, _ = self.command("check")
        for name in ("singlet", "relay_4f", "optos_slo", "polygon_scanner", "interferometer",
                     "achromatic_relay", "broadband_singlet_relay"):
            with self.subTest(design=name):
                self.assertIn(name, listing)
                self.assertIn(f"Checking {name}", preview)
        self.assertIn("Offline validation passed.", preview)

    def test_polygon_check_previews_requested_configuration_order(self):
        preview, _ = self.command("check", "polygon_scanner", "--angles-deg=0,-2,2")
        for number, angle in enumerate(("+0", "-2", "+2"), start=1):
            self.assertIn(f"Configuration {number}: wheel {angle}", preview)
        self.assertNotIn("Configuration 4:", preview)

    def test_build_uses_the_correct_builder_and_save_path(self):
        with patch("system_design.__main__.run", return_value=0) as sequential:
            self.command("build", "singlet", "--save-as", "output/trial.zmx")
            args, options = sequential.call_args
            self.assertEqual(args[0].save_as, Path("output/trial.zmx"))
            self.assertEqual(options["mode"], "extension")

        with patch("my_designs.polygon_scanner.build") as polygon:
            self.command("build", "polygon_scanner", "--angle-deg", "-2",
                         "--save-as", "output/trial_nsc.zmx", "--mode", "standalone")
            polygon.assert_called_once_with((-2.0,), PROJECT_ROOT / "output/trial_nsc.zmx", "standalone")

        with patch("my_designs.interferometer.design.build") as interferometer:
            self.command("build", "interferometer")
            args, _ = interferometer.call_args
            self.assertEqual(len(args[0]), 26)
            self.assertEqual(args[1], PROJECT_ROOT / "output/interferometer_nsc.zmx")
            self.assertEqual(args[2], "extension")

    def test_invalid_lens_path_stops_before_nsc_build(self):
        with patch("my_designs.polygon_scanner.build") as build:
            _, error = self.command("build", "polygon_scanner", "--save-as", "output/trial.csv",
                                    expected_status=1)
        self.assertIn("save_as must end in .zmx or .zos", error)
        build.assert_not_called()

    def test_json_recipe_uses_the_sequential_build_entry_point(self):
        with patch("system_design.__main__.run", return_value=0) as build:
            self.command("build", "my_designs/broadband_singlet_relay.json", "--mode", "standalone")
        args, options = build.call_args
        self.assertEqual(args[0].save_as, "output/broadband_singlet_relay.zmx")
        self.assertEqual(options["mode"], "standalone")

    def test_analyze_loads_a_reference_lens_and_passes_named_planes(self):
        lens = Path("reference_models/relay_4f.zmx")
        with patch("system_design.__main__.ZemaxSession") as connect, \
                patch("system_design.report.export_report", return_value=0) as export:
            self.command("analyze", str(lens), "--from", "Fourier plane", "--to", "image")
        connect.assert_called_once_with("standalone")
        session = connect.return_value.__enter__.return_value
        session.load.assert_called_once_with(lens)
        self.assertEqual(export.call_args.kwargs["first"], "Fourier plane")
        self.assertEqual(export.call_args.kwargs["last"], "image")

    def test_add_galvo_cli_passes_base_and_angles_to_staged_edit(self):
        with patch("system_design.interrupt.apply", return_value=0) as apply:
            self.command("add-mirror", "galvo", "--before", "Fourier plane", "--angles-deg=-2,0,2",
                         "--base-configuration", "2", "--preview")
        placements, = apply.call_args.args
        self.assertEqual(placements[0].before, "Fourier plane")
        self.assertEqual([pose.scan_deg for pose in placements[0].poses], [-2.0, 0.0, 2.0])
        self.assertTrue(apply.call_args.kwargs["preview_only"])
        self.assertEqual(apply.call_args.kwargs["base_configuration"], 2)
