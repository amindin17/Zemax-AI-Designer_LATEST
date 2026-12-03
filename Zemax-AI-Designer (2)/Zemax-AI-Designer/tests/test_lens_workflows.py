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
from system_design.session import ZemaxSession, read_lens

IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
SIDEWAYS = (0.0, 0.0, -1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0)
SURFACE_COLUMNS = Record(Par1=1, Par2=2, Par3=3, Par4=4, Par5=5, Par6=6)
ZOSPY = Record(constants=Record(Editors=Record(LDE=Record(SurfaceColumn=SURFACE_COLUMNS))))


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


def make_session():
    field = Record(X=0.0, Y=0.0, Weight=1.0)
    wave = Record(Wavelength=0.5876, Weight=1.0, IsPrimary=True)
    data = Record(Units=Record(LensUnits="Millimeters"), Aperture=Record(ApertureType="EntrancePupilDiameter",
                                                                        ApertureValue=6.0),
                  Fields=Record(NumberOfFields=1, GetField=lambda _: field, GetFieldType=lambda: "Angle"),
                  Wavelengths=Record(NumberOfWavelengths=1, GetWavelength=lambda _: wave))
    session = ZemaxSession()
    session.oss = Record(SystemID=1, Mode="Sequential", NeedsSave=True, SystemFile="relay.zmx",
                         LDE=Editor(), MCE=Configurations(), SystemData=data, update_status=Mock())
    session.zos = Record(disconnect=Mock())
    return session


class LensWorkflowTests(unittest.TestCase):
    def command(self, *args):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            status = main([str(arg) for arg in args])
        self.assertEqual(status, 0, output.getvalue())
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
