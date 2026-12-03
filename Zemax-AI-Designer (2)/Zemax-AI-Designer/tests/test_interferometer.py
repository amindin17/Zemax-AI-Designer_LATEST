"""Offline checks for the Michelson phase model and native configuration mapping."""

import math
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

from my_designs.interferometer import design as nsc
from my_designs.interferometer.fringes import bk7_index, camera_beams, intensity


class InterferometerTests(unittest.TestCase):
    def test_native_configurations_have_one_wavelength_and_one_swept_variable(self):
        states = nsc.make_configurations()
        self.assertEqual({state.wavelength_um for state in states}, {0.850, 1.300})
        for number in (1, 2):
            group = [state for state in states if state.wave_number == number]
            self.assertEqual({state.experiment for state in group},
                             {"nominal", "angle", "axial", "thickness"})
            for state in group:
                self.assertLessEqual(sum(value != 0 for value in
                                        (state.galvo_deg, state.sample_shift_um,
                                         state.thickness_change_um)), 1)
                source = nsc.make_components(state)[0]
                self.assertEqual(source.parameters["WaveNumber"], number)

    def test_both_wavelengths_have_overlapping_returns_and_resolved_carriers(self):
        for number in (1, 2):
            base = nsc.ScanState(wave_number=number)
            for angle in (-0.15, 0.0, 0.15):
                ref, front, back = camera_beams(replace(base, galvo_deg=angle))
                self.assertGreater(min(ref.right, front.right, back.right)
                                   - max(ref.left, front.left, back.left), 2.0)
                self.assertAlmostEqual(front.slope, back.slope, places=11)
                self.assertAlmostEqual(front.slope, math.sin(math.radians(2*angle)), places=11)
                pitch = base.wavelength_um / (1000*abs(front.slope - ref.slope))
                self.assertAlmostEqual(pitch, base.wavelength_um /
                                       (1000*math.sin(math.radians(2*nsc.REFERENCE_CARRIER_DEG))),
                                       places=4)

    def test_sample_motion_and_thickness_have_distinct_phase_periods(self):
        for number in (1, 2):
            base = nsc.ScanState(wave_number=number)
            wave = base.wavelength_um
            reference, front, back = base_beams = camera_beams(base)
            shifted = camera_beams(replace(base, sample_shift_um=wave/2))
            thickened = camera_beams(replace(base, thickness_change_um=wave/(2*bk7_index(wave))))

            self.assertAlmostEqual(shifted[0].path_at_center, reference.path_at_center)
            self.assertAlmostEqual(1000*(shifted[1].path_at_center - front.path_at_center), wave)
            self.assertAlmostEqual(1000*(shifted[2].path_at_center - back.path_at_center), wave)
            self.assertAlmostEqual(thickened[1].path_at_center, front.path_at_center)
            self.assertAlmostEqual(1000*(thickened[2].path_at_center - back.path_at_center), wave)
            self.assertAlmostEqual(intensity(shifted, 0.0, wave),
                                   intensity(base_beams, 0.0, wave))

    def test_configuration_writer_targets_the_four_native_cells(self):
        states = [nsc.ScanState(), nsc.ScanState(wave_number=2, galvo_deg=0.15),
                  nsc.ScanState(sample_shift_um=0.2, thickness_change_um=0.3)]
        numbers = {nsc.SOURCE: 1, nsc.GALVO: 2, nsc.SAMPLE: 4}
        objects = {
            1: SimpleNamespace(ObjectData=SimpleNamespace()),
            2: SimpleNamespace(),
            4: SimpleNamespace(ObjectData=SimpleNamespace()),
        }
        rows = []
        cells = {}

        def append_row():
            row = Mock()
            row.ChangeType.return_value = True
            row.GetOperandCell.side_effect = lambda configuration: cells.setdefault(
                (id(row), configuration), SimpleNamespace())
            rows.append(row)
            return row

        append_row()

        class Editor:
            CurrentConfiguration = 1
            AddConfiguration = Mock(return_value=True)

            @property
            def NumberOfOperands(self):
                return len(rows)

            def GetOperandAt(self, number):
                return rows[number - 1]

            def AddOperand(self):
                return append_row()

            def SetCurrentConfiguration(self, number):
                values = [cells[id(row), number].DoubleValue for row in rows]
                objects[1].ObjectData.WaveNumber = int(values[0])
                objects[2].TiltAboutY = values[1]
                objects[4].ZPosition = values[2]
                objects[4].ObjectData.Thickness = values[3]
                self.CurrentConfiguration = number

        mce = Editor()
        nsc.configure_scans(mce, SimpleNamespace(NPAR="NPAR", NPOS="NPOS"),
                            SimpleNamespace(GetObjectAt=objects.__getitem__), numbers, states)
        self.assertEqual([(row.Param1, row.Param2, row.Param3) for row in rows],
                         [(1, 1, 4), (1, 2, 5), (1, 4, 3), (1, 4, 5)])
        self.assertEqual(mce.AddConfiguration.call_count, 2)
        self.assertEqual(mce.CurrentConfiguration, 1)
