"""Offline regression tests for the staged edit and measurement workflows."""

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from my_designs import achromatic_relay
from my_designs._relay_sensitivity import DEFAULT_SPANS, plan_sweep, rank_sweep
from system_design.analysis import TracedRay
from system_design.design import PROJECT_ROOT, Design, validate
from system_design.interrupt import apply, place
from system_design.optics import fold_mirror, scan_mirror, singlet
from system_design.recipes import load_recipe
from system_design.report import chief_path, spot_statistics
from system_design.session import ZemaxSession


def editor_row(name, radius=0.0, thickness=0.0):
    return SimpleNamespace(Comment=name, Material="", Radius=radius, Thickness=thickness, TypeName="Standard")


class FakeEditor:
    def __init__(self, rows):
        self.rows = rows

    @property
    def NumberOfSurfaces(self):
        return len(self.rows)

    def GetSurfaceAt(self, index):
        return self.rows[index]

    def InsertNewSurfaceAt(self, index):
        new = editor_row("")
        self.rows.insert(index, new)
        return new


def fake_write(row, surface, _constants):
    row.Comment, row.Radius, row.Thickness = surface.name, surface.radius, surface.thickness
    row.Material = surface.material


class StagedEditTests(unittest.TestCase):
    def run_edit(self, directory, *, fail=False, preview=False, answer=True, placement=None):
        source = directory / "source.zmx"
        source.write_bytes(b"original")
        destination = directory / "edited.zmx"
        original_rows = [editor_row("object", thickness=40.0), editor_row("image", radius=50.0)]
        mce = SimpleNamespace(NumberOfConfigurations=1, CurrentConfiguration=1, NumberOfOperands=0)
        copied = SimpleNamespace(SystemID=2, LDE=FakeEditor(deepcopy(original_rows)),
                                 close=Mock(return_value=True), MCE=deepcopy(mce))
        if fail:
            copied.LDE.InsertNewSurfaceAt = Mock(return_value=None)
        original = SimpleNamespace(SystemID=1, SystemFile=str(source), Mode="Sequential", MCE=mce,
                                   LDE=FakeEditor(original_rows), copy_system=Mock(return_value=copied),
                                   SystemData=SimpleNamespace(Units=SimpleNamespace(LensUnits="Millimeters")))

        def save(path):
            copied.SystemFile = path
            Path(path).write_bytes(b"candidate")

        copied.save_as = Mock(side_effect=save)
        session = ZemaxSession()
        session.oss, session.zos = original, SimpleNamespace(disconnect=Mock())
        zospy = SimpleNamespace(constants=SimpleNamespace(Editors=SimpleNamespace(LDE=object())))
        out = io.StringIO()
        with patch.object(ZemaxSession, "open", return_value=session), patch.dict(sys.modules, {"zospy": zospy}), \
                patch("system_design.interrupt._write_surface", fake_write), \
                patch("system_design.interrupt._confirm", return_value=answer) as confirm, \
                redirect_stdout(out), redirect_stderr(out):
            edits = [placement or place(fold_mirror(), before="image")]
            status = apply(edits, save_as=destination, preview_only=preview)

        self.assertEqual(source.read_bytes(), b"original")
        self.assertEqual(original.LDE.NumberOfSurfaces, 2)
        self.assertEqual(original_rows[1].Radius, 50.0)
        original.copy_system.assert_called_once_with()
        copied.close.assert_called_once_with(saveifneeded=False)
        return status, destination, copied, out.getvalue(), confirm

    def test_failed_fold_is_discarded_with_original_radius_intact(self):
        with tempfile.TemporaryDirectory() as temporary:
            status, destination, staged, output, confirm = self.run_edit(Path(temporary), fail=True)
            self.assertEqual(status, 1)
            self.assertEqual(staged.LDE.rows[1].Radius, -50.0)
            self.assertFalse(destination.exists())
            self.assertIn("could not insert", output)
            confirm.assert_not_called()

    def test_cancel_and_preview_discard_the_staged_lens(self):
        for preview in (False, True):
            with self.subTest(preview=preview), tempfile.TemporaryDirectory() as temporary:
                status, destination, staged, output, confirm = self.run_edit(
                    Path(temporary), preview=preview, answer=False)
                self.assertEqual(status, 0)
                self.assertIn("radius 50 → -50", output)
                self.assertFalse(destination.exists())
                staged.save_as.assert_not_called()
                self.assertEqual(confirm.call_count, 0 if preview else 1)

    def test_confirmation_saves_a_separate_lens_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            status, destination, _, _, confirm = self.run_edit(Path(temporary))
            self.assertEqual(status, 0)
            self.assertEqual(destination.read_bytes(), b"candidate")
            confirm.assert_called_once()

    def test_galvo_is_configured_in_the_secondary_model_before_saving(self):
        placement = place(scan_mirror(), before="image", mechanical_angles_deg=[-2, 0, 2])
        with tempfile.TemporaryDirectory() as temporary, patch("system_design.interrupt.configure_mirrors") as configure:
            status, destination, staged, _, _ = self.run_edit(Path(temporary), placement=placement)
            self.assertEqual(status, 0)
            self.assertTrue(destination.is_file())
        model, mirrors, base, _ = configure.call_args.args
        self.assertIs(model, staged)
        self.assertEqual(base, 1)
        self.assertEqual(mirrors[0].entry, 1)
        self.assertEqual([p.scan_deg for p in mirrors[0].poses], [-2, 0, 2])


class OpticalWorkflowTests(unittest.TestCase):
    def test_folded_optic_and_lens_compile_into_the_incoming_frame(self):
        checked = validate(Design(surfaces=[fold_mirror().with_gap(20.0), [singlet(40).with_gap(10.0)]]))
        rows = checked.prescription.rows
        self.assertEqual(rows[2].thickness, -20.0)
        self.assertLess(rows[3].radius, 0.0)
        self.assertEqual(rows[3].thickness, -4.0)
        self.assertEqual(rows[-1].thickness, -10.0)

    def test_achromat_has_unit_inversion_and_less_paraxial_color_defocus(self):
        singlets = load_recipe(PROJECT_ROOT / "my_designs" / "broadband_singlet_relay.json")
        schott = {
            0.4861: {"N-BK7": 1.52238, "N-F2": 1.63208},
            0.5876: {"N-BK7": 1.51680, "N-F2": 1.62005},
            0.6563: {"N-BK7": 1.51432, "N-F2": 1.61506},
        }

        def trace(design, wavelength, height, slope):
            prescription = validate(design).prescription
            y = height + prescription.object_distance * slope
            index = 1.0
            for row in prescription.rows:
                next_index = schott[wavelength].get(row.material, 1.0)
                slope -= y * (next_index - index) / row.radius
                y += row.thickness * slope / next_index
                index = next_index
            return y

        relay = achromatic_relay.design
        self.assertAlmostEqual(trace(relay, 0.5876, 1.0, 0.02), -1.0, places=5)
        for wavelength in (0.4861, 0.6563):
            self.assertLess(abs(trace(relay, wavelength, 0.0, 0.02)),
                            abs(trace(singlets, wavelength, 0.0, 0.02)))

    def test_json_only_accepts_known_parts_and_settings(self):
        invalid = (
            '{"version":1, "parts":[{"type":"import","name":"os"}]}',
            '{"version":1, "save_as":"another.zmx", "parts":[{"type":"marker"}]}',
            '{"version":1, "parts":[{"type":"window","thickness":NaN}]}',
            '{"version":1, "version":1, "parts":[{"type":"marker"}]}',
        )
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "design.json"
            for spec in invalid:
                with self.subTest(spec=spec), self.assertRaises(ValueError):
                    path.write_text(spec, encoding="utf-8")
                    load_recipe(path)

    def test_spot_reports_centroid_rms_and_excluded_rays(self):
        rays = [TracedRay(error, vignette, x, 0.0, 0.0, 0.0, 1.0)
                for error, vignette, x in ((0, 0, -0.02), (0, 0, 0.0), (0, 2, 10.0), (3, 0, 10.0))]
        stats = spot_statistics(rays, mm_per_unit=1.0)
        self.assertAlmostEqual(stats["spot_rms_um"], 10.0)
        self.assertAlmostEqual(stats["centroid_x_mm"], -0.01)
        self.assertEqual(stats["pupil_pass_fraction"], 0.5)
        self.assertEqual((stats["vignetted_rays"], stats["failed_rays"]), (1, 1))

    def test_chief_opl_subtracts_reference_at_the_requested_wavelength(self):
        rows = [editor_row("object"), editor_row("glass front"), editor_row("glass back"), editor_row("image")]
        session = SimpleNamespace(lde=FakeEditor(rows))
        hits = {1: 0.0, 2: 5.0, 3: 50.0}
        paths = {1: 100.0, 3: 100.0 + 5.0 * 1.5168 + 45.0}

        def operand(_session, name, surface, wave, *_):
            self.assertEqual(wave, 2)
            return paths[surface] if name == "OPTH" else hits[surface] if name == "RAGZ" else 0.0

        with patch("system_design.report._ray", side_effect=operand):
            length, opl = chief_path(session, 1, 3, 2, (0.0, 0.0), 1.0)
        self.assertEqual(length, 50.0)
        self.assertAlmostEqual(opl, 52.584)

    def test_sweep_counts_unmeasurable_cases_and_ranks_degradation(self):
        trial = plan_sweep(DEFAULT_SPANS, 3)
        self.assertEqual(len(trial), 9)
        self.assertEqual([case.offset for case in trial if case.name == "spacing"], [-0.1, 0.1])
        template = {"unit": "mm", "field": 2, "wavelength_um": 0.532, "offset": 0.1}
        rows = [dict(template, perturbation=name, delta_rms_um=rms, pupil_pass_fraction=fraction)
                for name, rms, fraction in (("spacing", 1.5, 1.0), ("defocus", 4.0, 1.0), ("tilt", None, 0.0))]
        ranking = rank_sweep(rows, {"spacing": 0.1, "defocus": 0.1, "tilt": 0.1})
        self.assertEqual([row["perturbation"] for row in ranking], ["tilt", "defocus", "spacing"])
        self.assertEqual(ranking[0]["unmeasurable_cases"], 1)
        self.assertEqual(ranking[1]["worst_delta_rms_um"], 4.0)
