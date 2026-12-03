"""Exercise mirror poses, pickup solves and per-configuration reports offline."""

from __future__ import annotations

import csv
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from my_designs.interferometer.design import make_configurations
from my_designs.interferometer.fringes import configuration_report
from system_design.configurations import ConfiguredMirror, configure_mirrors, read_mirror_pose, travel_sign
from system_design.interrupt import _check_configuration_conflicts, _plan, place
from system_design.optics import fold_mirror, scan_mirror, singlet
from system_design.report import export_report


CONSTANTS = SimpleNamespace(
    MCE=SimpleNamespace(MultiConfigOperandType=SimpleNamespace(PRAM="PRAM")),
    LDE=SimpleNamespace(SurfaceColumn=SimpleNamespace(Par3=3, Par4=4)),
    SolveType=SimpleNamespace(SurfacePickup="SurfacePickup"),
    SolveStatus=SimpleNamespace(Success="Success"),
)


class Operand:
    def __init__(self, count, kind="MOFF", datatype="Double"):
        self.Type, self.Param1, self.Param2 = kind, 0, 0
        self.datatype = datatype
        self.cells = []
        for _ in range(count):
            self.append()

    def append(self):
        self.cells.append(SimpleNamespace(DataType=self.datatype, DoubleValue=0.0, IntegerValue=0, Value=""))

    def GetOperandCell(self, configuration):
        return self.cells[configuration - 1]

    def ChangeType(self, kind):
        self.Type = kind
        return True


class ConfigurationEditor:
    def __init__(self):
        self.NumberOfConfigurations = 2
        self.CurrentConfiguration = 2
        self.operands = [Operand(2, "WAVE"), Operand(2, "GLSS", "String")]
        for wavelength, glass, config in ((0.4861, "N-BK7", 1), (0.6563, "N-F2", 2)):
            self.operands[0].GetOperandCell(config).DoubleValue = wavelength
            self.operands[1].GetOperandCell(config).Value = glass

    @property
    def NumberOfOperands(self):
        return len(self.operands)

    def GetOperandAt(self, index):
        return self.operands[index - 1]

    def AddOperand(self):
        operand = Operand(self.NumberOfConfigurations)
        self.operands.append(operand)
        return operand

    def AddConfiguration(self, with_pickups):
        self.NumberOfConfigurations += 1
        for operand in self.operands:
            operand.append()
        return True

    def SetCurrentConfiguration(self, number):
        self.CurrentConfiguration = number
        return True


class TiltCell:
    def __init__(self, system, index, parameter):
        self.system, self.index, self.parameter = system, index, parameter
        self.pickup = None

    def CreateSolveType(self, _kind):
        return SimpleNamespace(_S_SurfacePickup=SimpleNamespace())

    def SetSolveData(self, data):
        self.pickup = data._S_SurfacePickup
        return "Success"

    @property
    def DoubleValue(self):
        if self.pickup:
            source = self.system.LDE.GetSurfaceAt(self.pickup.Surface).GetSurfaceCell(self.pickup.Column)
            return self.pickup.ScaleFactor * source.DoubleValue + self.pickup.Offset
        mce = self.system.MCE
        for row in mce.operands:
            if (row.Type, row.Param1, row.Param2) == ("PRAM", self.index, self.parameter):
                return row.GetOperandCell(mce.CurrentConfiguration).DoubleValue
        return 0.0


def model(*, reverse=False):
    mce = ConfigurationEditor()
    system = SimpleNamespace(Mode="Sequential", MCE=mce)
    rows = []

    def add(name, kind="Standard", material=""):
        index = len(rows)
        cells = {parameter: TiltCell(system, index, parameter) for parameter in (3, 4)}
        rows.append(SimpleNamespace(Comment=name, TypeName=kind, Material=material, GetSurfaceCell=cells.__getitem__))

    add("object")
    if reverse:
        add("upstream mirror", material="MIRROR")
    add("entry", "Coordinate Break")
    add("test mirror", material="MIRROR")
    add("exit", "Coordinate Break")
    add("image")
    system.LDE = SimpleNamespace(NumberOfSurfaces=len(rows), GetSurfaceAt=rows.__getitem__)
    return system


def control(step, system):
    entry = 2 if system.LDE.NumberOfSurfaces == 6 else 1
    return ConfiguredMirror("test mirror", entry, travel_sign(system.LDE, entry),
                            step.optic.mirror_pose, step.poses)


class MirrorConfigurationTests(unittest.TestCase):
    def test_existing_configs_and_baseline_are_preserved_with_linked_galvo_poses(self):
        system = model()
        placement = place(scan_mirror(), before="image", mechanical_angles_deg=[-2, 0, 2])
        with redirect_stdout(io.StringIO()):
            configure_mirrors(system, [control(placement, system)], 2, CONSTANTS)
        mce = system.MCE
        self.assertEqual(mce.CurrentConfiguration, 2)
        self.assertEqual(mce.NumberOfConfigurations, 4)
        wavelengths, glasses, angles = mce.operands
        self.assertEqual([c.DoubleValue for c in wavelengths.cells], [0.4861, 0.6563, 0.6563, 0.6563])
        self.assertEqual([c.Value for c in glasses.cells], ["N-BK7", "N-F2", "N-F2", "N-F2"])
        self.assertEqual((angles.Type, angles.Param1, angles.Param2), ("PRAM", 1, 3))
        self.assertEqual([c.DoubleValue for c in angles.cells], [45.0, 45.0, 43.0, 47.0])
        with patch.dict(sys.modules, {"zospy": SimpleNamespace(constants=SimpleNamespace(Editors=CONSTANTS))}):
            for number, expected in ((1, 0), (2, 0), (3, -2), (4, 2)):
                mce.SetCurrentConfiguration(number)
                pose = read_mirror_pose(system, "test mirror")
                self.assertAlmostEqual(pose["fold_tilt_deg"], 45.0)
                self.assertAlmostEqual(pose["mechanical_scan_deg"], expected)
                self.assertAlmostEqual(pose["optical_scan_deg"], 2 * expected)
            angles.GetOperandCell(4).DoubleValue = 48.0
            pose = read_mirror_pose(system, "test mirror")
            self.assertAlmostEqual(pose["fold_tilt_deg"], 45.0)
            self.assertAlmostEqual(pose["mechanical_scan_deg"], 3.0)

    def test_alternate_folds_follow_the_mirror_even_after_an_upstream_reflection(self):
        system = model(reverse=True)
        placement = place(fold_mirror(turn="+x"), before="image", fold_angles_deg=[40, 45, 50])
        with redirect_stdout(io.StringIO()):
            configure_mirrors(system, [control(placement, system)], 2, CONSTANTS)
        mce = system.MCE
        angles = mce.operands[-1]
        self.assertEqual((angles.Param1, angles.Param2), (2, 4))
        self.assertEqual([c.DoubleValue for c in angles.cells], [45.0, 45.0, 40.0, 50.0])
        for number, expected in ((3, 40.0), (4, 50.0)):
            mce.SetCurrentConfiguration(number)
            exit_tilt = system.LDE.GetSurfaceAt(4).GetSurfaceCell(4).DoubleValue
            self.assertEqual(exit_tilt, expected)

    def test_angle_input_rejects_conflicting_or_invalid_placements(self):
        with self.assertRaisesRegex(ValueError, "scan_mirror"):
            place(singlet(50), before=3, mechanical_angles_deg=[1, 2])
        with self.assertRaisesRegex(ValueError, "once"):
            place(scan_mirror(), before=3, mechanical_angles_deg=[1, 1])
        with self.assertRaisesRegex(ValueError, "between"):
            place(scan_mirror(), before=3, mechanical_angles_deg=[46])
        zero_fold = place(fold_mirror(0), before=3, fold_angles_deg=[0, 45])
        self.assertEqual(len(zero_fold.optic.rows), 3)

    def test_existing_thickness_operand_that_would_override_edit_is_detected(self):
        system = model()
        adjacent = system.LDE.GetSurfaceAt(1)
        adjacent.Thickness = 20.0
        placement = place(scan_mirror(), before=2, mechanical_angles_deg=[-2, 0, 2])
        step = _plan(system.LDE, placement)
        operand = system.MCE.AddOperand()
        operand.ChangeType("THIC")
        operand.Param1 = 1
        with self.assertRaisesRegex(ValueError, "THIC operand .* surface 1"):
            _check_configuration_conflicts(system.LDE, system.MCE, [step])

    def test_report_traces_all_configurations_and_restores_selection(self):
        system = model()
        placement = place(scan_mirror(), before="image", mechanical_angles_deg=[0, -2, 2])
        with redirect_stdout(io.StringIO()):
            configure_mirrors(system, [control(placement, system)], 2, CONSTANTS)
        session = SimpleNamespace(oss=system, lde=system.LDE)

        def measure(current, **kwargs):
            self.assertEqual(kwargs["path"], (2, 4))
            return [{"configuration": current.oss.MCE.CurrentConfiguration, "spot_rms_um": 4.0}]

        with TemporaryDirectory() as directory, redirect_stdout(io.StringIO()), \
                patch("system_design.report.measure_spots", side_effect=measure), \
                patch.dict(sys.modules, {"zospy": SimpleNamespace(constants=SimpleNamespace(Editors=CONSTANTS))}):
            output = Path(directory)
            export_report(session, output, first="test mirror", last="image",
                          all_configurations=True, mirror="test mirror")
            with (output / "spot_and_path.csv").open(newline="", encoding="utf-8") as stream:
                result = list(csv.DictReader(stream))
        self.assertEqual([int(row["configuration"]) for row in result], [1, 2, 3, 4])
        self.assertEqual([float(row["mechanical_scan_deg"]) for row in result], [0, 0, -2, 2])
        self.assertEqual(system.MCE.CurrentConfiguration, 2)

    def test_michelson_report_matches_the_native_pose_order(self):
        rows = configuration_report([-1.0, 0.0, 1.0])
        states = make_configurations()
        self.assertEqual([row["configuration"] for row in rows], list(range(1, len(states) + 1)))
        for row, state in zip(rows, states):
            self.assertEqual(row["wavelength_nm"], 1000 * state.wavelength_um)
            self.assertEqual(row["galvo_deg_mechanical"], state.galvo_deg)
            self.assertGreater(row["beam_overlap_mm"], 0.0)
            self.assertAlmostEqual(row["front_opd_um_at_center"],
                                   1000*(row["front_opl_mm_at_center"] - row["reference_opl_mm_at_center"]))
