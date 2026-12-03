"""Regression tests for the lens workflows using native API-shaped fixtures."""

import csv
import io
import json
import math
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace as Record
from unittest.mock import Mock, patch

from system_design.__main__ import main
from system_design.analysis import TracedRay
from system_design.motion import _translate
from system_design.report import write_rows
from system_design.session import ZemaxSession, read_lens

IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
SIDEWAYS = (0.0, 0.0, -1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0)
SURFACE_COLUMNS = Record(Par1=1, Par2=2, Par3=3, Par4=4, Par5=5, Par6=6)
ZOSPY = Record(constants=Record(Editors=Record(LDE=Record(
    SurfaceColumn=SURFACE_COLUMNS, TiltDecenterOrderType=Record(Decenter_Tilt="decentre first")))))


def surface(comment, label, thickness=0.0, material=""):
    return Record(Comment=comment, label=label, Thickness=thickness, Material=material,
                  Type="Standard", TypeName="Standard", Radius=0.0, Conic=0.0, Coating="",
                  SemiDiameter=6.0, MechanicalSemiDiameter=7.0, IsStop=False,
                  ApertureData=Record(CurrentType="None"),
                  RadiusCell=Record(Solve="Fixed"), ThicknessCell=Record(Solve="Fixed"),
                  TypeData=Record(IgnoreSurface=False, IsGlobalCoordinateReference=False),
                  TiltDecenterData=Record(BeforeAfterSurfaceEnabled=False, CoordinateReturnEnabled=False))


class Editor:
    def __init__(self, *, folded=False):
        direction = -1 if folded else 1
        self.folded = folded
        self.rows = [
            surface("object", 0, 30.0), surface("Fourier plane", 1, direction * 20.0, "MIRROR" if folded else ""),
            surface("front", 2, direction * 5.0, "N-BK7"), surface("back", 3, direction * 30.0),
            surface("image", 0),
        ]
        self.rows[1].TypeData.IsGlobalCoordinateReference = True

    @property
    def NumberOfSurfaces(self):
        return len(self.rows)

    def GetSurfaceAt(self, index):
        return self.rows[index]

    def GetLabel(self, index):
        return True, self.rows[index].label

    def GetGlobalMatrix(self, index):
        if self.folded and index >= 2:
            x = -sum(row.Thickness for row in self.rows[1:index])
            return True, *SIDEWAYS, x, 0.0, self.rows[0].Thickness
        z = sum(row.Thickness for row in self.rows[:index])
        return True, *IDENTITY, 0.0, 0.0, z


class Configurations:
    NumberOfConfigurations = 2
    NumberOfOperands = 0
    CurrentConfiguration = 2

    def SetCurrentConfiguration(self, number):
        self.CurrentConfiguration = number


class AlignmentEditor(Editor):
    """Fake native insertion with stable surface IDs and a known local transform."""

    def __init__(self, mce, *, drift=False, reject_large_x=False):
        super().__init__()
        self.mce, self.drift, self.reject_large_x = mce, drift, reject_large_x
        self.edit = None
        self.poses = {}
        for index, row in enumerate(self.rows):
            row.uid = index + 100
            self.poses[row.uid] = super().GetGlobalMatrix(index)

    def GetId(self, index):
        return self.rows[index].uid

    def GetGlobalMatrix(self, index):
        uid = self.GetId(index)
        pose = self.poses[uid]
        if self.drift and uid == 104 and self.edit and self.mce.CurrentConfiguration == 2:
            return (*pose[:-1], pose[-1] + 0.1)
        return pose

    def GetTool_TiltDecenterElements(self):
        return Record()

    def RunTool_TiltDecenterElements(self, settings):
        if self.reject_large_x and settings.DecenterX > 0.075:
            return Record(Message="test trial rejected")
        self.edit = settings
        start, finish = settings.FirstSurface, settings.LastSurface
        angle = math.radians(settings.TiltX)
        c, s = math.cos(angle), math.sin(angle)
        r = (1.0, 0.0, 0.0, 0.0, c, -s, 0.0, s, c)
        pivot_z = self.poses[self.GetId(start)][-1] + settings.PivotZ
        for index in range(start, finish + 1):
            uid = self.GetId(index)
            dz = self.poses[uid][-1] - pivot_z
            self.poses[uid] = (True, *r, settings.DecenterX, settings.DecenterY - s*dz, pivot_z + c*dz)
        for index, uid in ((finish + 1, 500), (start, 501)):
            row = surface(settings.CoordinateBreakComment, 0)
            row.uid, row.TypeName = uid, "Coordinate Break"
            self.rows.insert(index, row)
            self.poses[uid] = (True, *IDENTITY, 0.0, 0.0, pivot_z)
        return None


def make_session():
    field = Record(X=0.0, Y=0.0, Weight=1.0)
    wave = Record(Wavelength=0.5876, Weight=1.0, IsPrimary=True)
    data = Record(Units=Record(LensUnits="Millimeters"), Aperture=Record(ApertureType="EntrancePupilDiameter",
                                                                        ApertureValue=6.0, AfocalImageSpace=False),
                  Fields=Record(NumberOfFields=1, GetField=lambda _: field, GetFieldType=lambda: "Angle"),
                  Wavelengths=Record(NumberOfWavelengths=1, GetWavelength=lambda _: wave))
    session = ZemaxSession()
    session.oss = Record(SystemID=1, Mode="Sequential", NeedsSave=True, SystemFile="relay.zmx",
                         LDE=Editor(), MCE=Configurations(), SystemData=data, update_status=Mock())
    session.zos = Record(disconnect=Mock())
    return session


class LensWorkflowTests(unittest.TestCase):
    def command(self, *args, expected_status=0):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            status = main([str(arg) for arg in args])
        self.assertEqual(status, expected_status, output.getvalue())
        return output.getvalue()

    def test_inspect_and_compare_manual_changes_with_an_inserted_surface(self):
        session = make_session()
        with tempfile.TemporaryDirectory() as work, patch.object(ZemaxSession, "open", return_value=session), \
                patch.dict(sys.modules, {"zospy": ZOSPY}):
            first, second = Path(work) / "before.json", Path(work) / "after.json"
            sheet, difference = Path(work) / "alignment.csv", Path(work) / "difference.json"
            self.command("inspect", "--output", first, "--alignment-csv", sheet)
            with sheet.open(newline="", encoding="utf-8") as stream:
                aligned = list(csv.DictReader(stream))
            self.assertEqual(aligned[2]["vertex_z_mm"], "50.0")
            self.assertEqual(aligned[2]["global_reference_surface"], "1")
            self.assertEqual(aligned[2]["local_z_axis_z"], "1.0")

            rows = session.lde.rows
            rows[2].Radius, rows[2].Comment = 60.0, "renamed front"
            rows.insert(2, surface("new plane", 100))
            self.command("inspect", "--output", second)
            self.command("compare", first, second, "--output", difference)
            changes = json.loads(difference.read_text())["changes"]
            by_property = {change["property"]: change for change in changes}
            self.assertEqual(by_property["configuration 2.surface 2 (front).radius_mm"]["after"], 60.0)
            self.assertEqual(by_property["configuration 2.surface 2 (front).comment"]["after"], "renamed front")
            self.assertEqual(by_property["configuration 2.surface 2 (new plane)"]["kind"], "added")
            self.assertEqual(len([c for c in changes if c["kind"] == "added"]), 1)

    def test_configuration_reads_use_a_copy_of_the_open_model(self):
        session = make_session()
        staged = Record(SystemID=2, MCE=Configurations(), close=Mock(return_value=True))
        staged.MCE.CurrentConfiguration = 1
        session.oss.copy_system = Mock(return_value=staged)
        with patch.object(ZemaxSession, "open", return_value=session):
            with read_lens(isolate=True) as (view, source):
                self.assertIs(view.oss, staged)
                self.assertEqual(staged.MCE.CurrentConfiguration, 2)
                staged.MCE.SetCurrentConfiguration(1)
                self.assertEqual(session.oss.MCE.CurrentConfiguration, 2)
                self.assertEqual(source, {"file": "relay.zmx", "modified": True})
        staged.close.assert_called_once_with(saveifneeded=False)

    def test_diagnostics_attributes_loss_and_writes_local_footprints(self):
        session = make_session()
        aperture = Record(XHalfWidth=2.0, YHalfWidth=1.0, ApertureXDecenter=0.25, ApertureYDecenter=-0.4)
        session.lde.rows[2].ApertureData = Record(CurrentType="RectangularAperture",
                                                CurrentTypeSettings=Record(_S_RectangularAperture=aperture))
        session.oss.copy_system = Mock(return_value=Record(
            SystemID=2, Mode="Sequential", LDE=session.lde, SystemData=session.system_data, MCE=Configurations(),
            close=Mock(return_value=True)))

        def trace(view, index, pupil, wave, *, field):
            rays = [
                TracedRay(0, 0, 0.0, 0.0, 0.0, 0.0, 1.0),
                TracedRay(0, 2, 3.0, 0.25, 0.0, 0.0, 1.0),
                TracedRay(0, 2, math.nan, 0.0, 0.0, 0.0, 1.0),
                TracedRay(0, 1, 7.0, 8.0, 0.0, 0.0, 1.0),
                TracedRay(4, 2, 0.0, 0.0, 0.0, 0.0, 1.0),
            ]
            if view.oss.MCE.CurrentConfiguration == 1:
                return [rays[0]] * len(pupil)
            return rays if index >= 2 else [rays[0]] * len(pupil)

        with tempfile.TemporaryDirectory() as work, patch.object(ZemaxSession, "open", return_value=session), \
                patch("system_design.diagnostics.trace_normalized_rays", side_effect=trace):
            report = self.command("diagnose", "--all-configurations", "--pupil-grid", "3",
                                  "--surface", "front", "--output-dir", work)
            self.assertIn("2/5 at surface 2 (front), configuration 2", report)
            with (Path(work) / "ray_summary.csv").open(newline="", encoding="utf-8") as stream:
                nominal, scanned = list(csv.DictReader(stream))
            self.assertEqual(nominal["pupil_pass_fraction"], "1.0")
            self.assertEqual(scanned["failed_rays"], "1")
            self.assertEqual(scanned["first_vignetted_surface"], "1")
            self.assertEqual(scanned["most_clipped_surface"], "2")
            with (Path(work) / "clipping_surfaces.csv").open(newline="", encoding="utf-8") as stream:
                front = next(row for row in csv.DictReader(stream) if row["surface"] == "2")
            self.assertEqual(front["center_x_mm"], "0.25")
            self.assertEqual(front["half_width_y_mm"], "1.0")
            with (Path(work) / "footprints.csv").open(newline="", encoding="utf-8") as stream:
                points = [row for row in csv.DictReader(stream)
                          if row["surface"] == "2" and row["configuration"] == "2"]
            self.assertEqual([row["status"] for row in points],
                             ["reached", "clipped_here", "no_intercept", "clipped_before", "trace_failed"])
            self.assertEqual([row["x_mm"] for row in points], ["0.0", "3.0", "", "", ""])
        self.assertEqual(session.oss.MCE.CurrentConfiguration, 2)

    def test_staged_move_keeps_the_source_and_image_plane(self):
        session = make_session()
        staged = Record(SystemID=2, LDE=deepcopy(session.lde), MCE=Configurations(),
                        update_status=Mock(), close=Mock(return_value=True))
        session.oss.copy_system = Mock(return_value=staged)

        def save(path):
            staged.SystemFile = path
            Path(path).write_bytes(b"edited copy")

        staged.save_as = save
        with tempfile.TemporaryDirectory() as work, patch.object(ZemaxSession, "open", return_value=session):
            source, destination = Path(work) / "source.zmx", Path(work) / "shifted.zmx"
            source.write_bytes(b"original")
            session.oss.SystemFile = str(source)
            result = self.command("move-axial", "--first", "front", "--last", "back", "--offset-mm", "0.1",
                                  "--save-as", destination, "--yes")
            self.assertEqual(source.read_bytes(), b"original")
            self.assertEqual(destination.read_bytes(), b"edited copy")
            self.assertIn("in 2 configuration(s)", result)
        self.assertEqual(staged.LDE.GetGlobalMatrix(4), session.lde.GetGlobalMatrix(4))
        self.assertAlmostEqual(staged.LDE.rows[1].Thickness, 20.1)
        self.assertAlmostEqual(staged.LDE.rows[2].Thickness, 5.0)
        self.assertAlmostEqual(staged.LDE.rows[3].Thickness, 29.9)
        self.assertEqual(staged.MCE.CurrentConfiguration, 2)
        staged.close.assert_called_once_with(saveifneeded=False)

    def test_folded_move_uses_signed_thickness_and_checks_gap_solves(self):
        system = Record(LDE=Editor(folded=True), MCE=Configurations(), update_status=Mock())
        image = system.LDE.GetGlobalMatrix(4)
        with redirect_stdout(io.StringIO()):
            _translate(system, 2, 3, 1.0)
        self.assertEqual(system.LDE.rows[1].Thickness, -21.0)
        self.assertEqual(system.LDE.rows[3].Thickness, -29.0)
        self.assertEqual(system.LDE.GetGlobalMatrix(4), image)
        with self.assertRaisesRegex(ValueError, "exceeds the 29 mm gap"):
            _translate(system, 2, 3, 30.0)
        self.assertEqual(system.LDE.rows[3].Thickness, -29.0)
        system.LDE.rows[3].ThicknessCell.Solve = "SurfacePickup"
        with self.assertRaisesRegex(ValueError, "controlled by a solve"):
            _translate(system, 2, 3, 0.1)

    def test_move_rejects_a_downstream_position_change_in_another_pose(self):
        system = Record(LDE=Editor(), MCE=Configurations(), update_status=Mock())
        system.MCE.CurrentConfiguration = 1
        native_frame = system.LDE.GetGlobalMatrix

        def frame(index):
            *matrix, z = native_frame(index)
            if index == 4 and system.MCE.CurrentConfiguration == 2:
                z += system.LDE.rows[1].Thickness - 20.0
            return (*matrix, z)

        system.LDE.GetGlobalMatrix = frame
        with self.assertRaisesRegex(ValueError, "Configuration 2: .* geometry at surface 4"):
            _translate(system, 2, 3, 0.1)
        self.assertEqual(system.MCE.CurrentConfiguration, 1)

    def test_group_alignment_inserts_breaks_and_keeps_the_image_vertex(self):
        session = make_session()
        mce = Configurations()
        staged = Record(SystemID=2, LDE=AlignmentEditor(mce), MCE=mce, update_status=Mock(),
                        close=Mock(return_value=True), save_as=Mock())
        session.oss.copy_system = Mock(return_value=staged)
        fixed_image = staged.LDE.GetGlobalMatrix(4)
        with patch.object(ZemaxSession, "open", return_value=session), patch.dict(sys.modules, {"zospy": ZOSPY}):
            result = self.command("align-group", "--first", "front", "--last", "back", "--dy-mm", 0.05,
                                  "--tilt-x-deg", 0.2, "--pivot-z-mm", 2.5, "--preview")
        self.assertIn("Aligned surfaces 3 through 4", result)
        self.assertIn("2 configuration(s)", result)
        self.assertEqual(staged.LDE.NumberOfSurfaces, 7)
        self.assertEqual(staged.LDE.GetGlobalMatrix(6), fixed_image)
        self.assertEqual(staged.LDE.edit.Order, "decentre first")
        self.assertEqual(staged.LDE.edit.PivotZ, 2.5)
        self.assertEqual(session.lde.NumberOfSurfaces, 5)
        staged.save_as.assert_not_called()
        staged.close.assert_called_once_with(saveifneeded=False)

    def test_group_alignment_rejects_unplanned_image_motion_in_any_pose(self):
        session = make_session()
        mce = Configurations()
        mce.CurrentConfiguration = 1
        session.oss.MCE.CurrentConfiguration = 1
        staged = Record(SystemID=2, LDE=AlignmentEditor(mce, drift=True), MCE=mce, update_status=Mock(),
                        close=Mock(return_value=True), save_as=Mock())
        session.oss.copy_system = Mock(return_value=staged)
        with patch.object(ZemaxSession, "open", return_value=session), patch.dict(sys.modules, {"zospy": ZOSPY}):
            result = self.command("align-group", "--first", "front", "--last", "back", "--tilt-x-deg", 0.2,
                                  "--yes", expected_status=1)
        self.assertIn("Configuration 2: unplanned position or orientation change at surface 4", result)
        self.assertEqual(staged.MCE.CurrentConfiguration, 1)
        self.assertEqual(session.lde.NumberOfSurfaces, 5)
        staged.save_as.assert_not_called()
        staged.close.assert_called_once_with(saveifneeded=False)

    def test_alignment_sweep_preserves_successful_trials_and_checks_both_signs(self):
        session = make_session()
        copies = []

        def new_copy():
            mce = Configurations()
            copy = Record(SystemID=len(copies) + 2, Mode="Sequential", MCE=mce,
                          LDE=AlignmentEditor(mce, reject_large_x=True), SystemData=session.system_data,
                          update_status=Mock(), close=Mock(return_value=True))
            copies.append(copy)
            return copy

        def trace(view, index, pupil, wave, *, field):
            edit = view.lde.edit
            assert index == view.lde.NumberOfSurfaces - 1
            shift = max(abs(edit.DecenterX), abs(edit.DecenterY)) if edit else 0.0
            spread = 0.02 + 0.5 * shift
            return [TracedRay(0, 0, x*spread, y*spread, 0.0, 0.0, 1.0) for x, y in pupil]

        session.oss.copy_system = Mock(side_effect=new_copy)
        with tempfile.TemporaryDirectory() as directory, patch.object(ZemaxSession, "open", return_value=session), \
                patch.dict(sys.modules, {"zospy": ZOSPY}), patch("system_design.report.trace_normalized_rays", side_effect=trace):
            output = Path(directory)
            self.command("sweep-alignment", "--first", "front", "--last", "back", "--pupil-grid", 3,
                         "--steps", 5, "--decenter-mm", 0.1, "--tilt-deg", 0, "--max-rms-um", 50,
                         "--output-dir", output, expected_status=1)
            with (output / "alignment_ranking.csv").open(newline="", encoding="utf-8") as stream:
                x_dec, y_dec = list(csv.DictReader(stream))
            self.assertEqual((x_dec["axis"], x_dec["failed_trials"]), ("decenter_x", "1"))
            self.assertEqual((y_dec["axis"], y_dec["passing_symmetric_span"]), ("decenter_y", "0.05"))
            with (output / "alignment_trials.csv").open(newline="", encoding="utf-8") as stream:
                rejected = [row for row in csv.DictReader(stream) if row["error"]]
                self.assertEqual([(r["axis"], r["offset"]) for r in rejected], [("decenter_x", "0.1")])
            with (output / "alignment_sweep.csv").open(newline="", encoding="utf-8") as stream:
                self.assertEqual(len(list(csv.DictReader(stream))), 16)
        self.assertEqual(len(copies), 9)
        self.assertEqual(session.oss.MCE.CurrentConfiguration, 2)
        self.assertEqual(session.lde.NumberOfSurfaces, 5)
        for copy in copies:
            copy.close.assert_called_once_with(saveifneeded=False)

    def test_refocus_chooses_a_shared_plane_without_trading_away_baseline_rays(self):
        session = make_session()
        session.oss.LDE = Editor(folded=True)
        staged = Record(SystemID=2, LDE=deepcopy(session.lde), MCE=Configurations(), SystemData=session.system_data,
                        update_status=Mock(), close=Mock(return_value=True))
        session.oss.copy_system = Mock(return_value=staged)

        def save(path):
            staged.SystemFile = path
            Path(path).write_bytes(b"refocused copy")

        staged.save_as = save

        def trace(view, index, pupil, wave, *, field):
            current = view.oss.MCE.CurrentConfiguration
            shift = -view.lde.GetSurfaceAt(index - 1).Thickness - 30.0
            perfect = 0.75 if current == 1 else 0.25
            spread = 0.01 + 0.1 * abs(perfect - shift)
            vignetted = len(pupil) - 1
            if shift == 1.0:
                # This trial returns a deceptively small spot with the same
                # ray count, because a different pupil sample is missing.
                spread, vignetted = 0.001, 0
            return [TracedRay(0, index if i == vignetted else 0, spread*x, spread*y, 0.0, 0.0, 1.0)
                    for i, (x, y) in enumerate(pupil)]

        with tempfile.TemporaryDirectory() as directory, patch.object(ZemaxSession, "open", return_value=session), \
                patch("system_design.focus.trace_normalized_rays", side_effect=trace):
            work = Path(directory)
            destination = work / "refocused.zmx"
            self.command("refocus", "--span-mm", 1, "--steps", 5, "--pupil-grid", 3, "--output-dir", work,
                         "--save-as", destination, "--yes")
            self.assertEqual(destination.read_bytes(), b"refocused copy")
            with (work / "focus_trials.csv").open(newline="", encoding="utf-8") as stream:
                trials = list(csv.DictReader(stream))
            chosen = next(row for row in trials if row["selected"] == "True")
            self.assertEqual(chosen["offset_mm"], "0.5")
            false_minimum = next(row for row in trials if row["offset_mm"] == "1.0")
            self.assertEqual(false_minimum["lowest_pupil_pass_fraction"], "0.8")
            self.assertEqual(false_minimum["lost_baseline_rays"], "2")
            self.assertEqual(false_minimum["eligible"], "False")

            verdict = self.command("review-analysis", work / "focus_after.csv", "--baseline", work / "focus_before.csv",
                                   "--max-rms-increase-um", 0, "--min-pass-fraction", 0.75,
                                   "--output", work / "assessment.csv")
            self.assertIn("2/2 cases passed", verdict)
        self.assertEqual(session.lde.GetSurfaceAt(3).Thickness, -30.0)
        self.assertEqual(staged.LDE.GetSurfaceAt(3).Thickness, -30.5)
        self.assertEqual(staged.MCE.CurrentConfiguration, 2)
        staged.close.assert_called_once_with(saveifneeded=False)

    def test_refocus_keeps_the_baseline_when_no_position_improves_it(self):
        session = make_session()
        staged = Record(SystemID=2, LDE=deepcopy(session.lde), MCE=Configurations(), SystemData=session.system_data,
                        update_status=Mock(), close=Mock(return_value=True), save_as=Mock())
        session.oss.copy_system = Mock(return_value=staged)
        rays = [TracedRay(0, 0, x, y, 0.0, 0.0, 1.0) for x, y in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1))]
        with tempfile.TemporaryDirectory() as directory, patch.object(ZemaxSession, "open", return_value=session), \
                patch("system_design.focus.trace_normalized_rays", return_value=rays):
            work = Path(directory)
            result = self.command("refocus", "--steps", 3, "--pupil-grid", 3, "--output-dir", work,
                                  "--save-as", work / "focus.zmx", "--yes")
            self.assertIn("starting focus is already the best", result)
            self.assertEqual((work / "focus_after.csv").read_bytes(), (work / "focus_before.csv").read_bytes())
        self.assertEqual(staged.LDE.GetSurfaceAt(3).Thickness, 30.0)
        staged.save_as.assert_not_called()

    def test_refocus_rejects_an_image_gap_driven_by_the_configuration_editor(self):
        session = make_session()
        mce = Configurations()
        mce.NumberOfOperands = 1
        mce.GetOperandAt = Mock(return_value=Record(Type="THIC", Param1=3))
        staged = Record(SystemID=2, LDE=deepcopy(session.lde), MCE=mce, SystemData=session.system_data,
                        close=Mock(return_value=True), save_as=Mock())
        session.oss.copy_system = Mock(return_value=staged)
        with patch.object(ZemaxSession, "open", return_value=session), patch("system_design.focus.trace_normalized_rays") as trace:
            result = self.command("refocus", "--preview", expected_status=1)
        self.assertIn("Surface 3 thickness is controlled by a THIC", result)
        trace.assert_not_called()
        staged.save_as.assert_not_called()

    def test_review_checks_rms_pupil_pass_and_named_optical_path_endpoints(self):
        baseline = dict(configuration=1, field=1, wavelength=1, field_x=0.0, field_y=0.0, wavelength_um=0.5876,
                        spot_rms_um=5.0, valid_rays=9, vignetted_rays=1, failed_rays=0, pupil_pass_fraction=0.9,
                        optical_path_mm=70.0, path_first_surface=1, path_last_surface=7,
                        path_first_comment="stop", path_last_comment="image")
        changed = dict(baseline, spot_rms_um=8.0, valid_rays=8, failed_rays=1, pupil_pass_fraction=0.8,
                       optical_path_mm=70.1, path_last_surface=8)
        with tempfile.TemporaryDirectory() as directory:
            before, after, result = (Path(directory) / filename for filename in ("before.csv", "after.csv", "review.csv"))
            write_rows(before, [baseline, dict(baseline, configuration=2)])
            write_rows(after, [changed])
            self.command("review-analysis", after, "--baseline", before, "--max-rms-um", 7,
                         "--min-pass-fraction", 0.9, "--max-rms-increase-um", 2, "--max-opl-change-mm", 0.05,
                         "--output", result, expected_status=1)
            with result.open(newline="", encoding="utf-8") as stream:
                regression, missing = list(csv.DictReader(stream))
        self.assertIn("RMS spot exceeds limit", regression["issues"])
        self.assertIn("pupil pass fraction below limit", regression["issues"])
        self.assertIn("absolute OPL change exceeds limit", regression["issues"])
        self.assertAlmostEqual(float(regression["delta_optical_path_mm"]), 0.1)
        self.assertEqual(regression["delta_rms_um"], "3.0")
        self.assertEqual(missing["issues"], "case missing from current report")

    def test_review_does_not_pair_measurements_taken_at_different_fields(self):
        row = dict(configuration=1, field=1, wavelength=1, field_x=0.0, field_y=0.0, wavelength_um=0.5876,
                   spot_rms_um=5.0, valid_rays=5, vignetted_rays=0, failed_rays=0, pupil_pass_fraction=1.0)
        with tempfile.TemporaryDirectory() as directory:
            before, after, result = (Path(directory) / filename for filename in ("before.csv", "after.csv", "review.csv"))
            write_rows(before, [row])
            write_rows(after, [dict(row, field_y=2.0, spot_rms_um=1.0)])
            self.command("review-analysis", after, "--baseline", before, "--output", result, expected_status=1)
            with result.open(newline="", encoding="utf-8") as stream:
                verdict = next(csv.DictReader(stream))
        self.assertEqual(verdict["issues"], "field coordinates or wavelength differ")
        self.assertEqual(verdict["delta_rms_um"], "")
