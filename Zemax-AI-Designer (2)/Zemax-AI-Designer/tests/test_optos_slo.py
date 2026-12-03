"""Offline regressions for scanner poses, ellipsoid geometry and scan reporting."""

from math import atan2, cos, degrees, hypot, radians, sin
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from my_designs.optos_slo.design import ELLIPSOID, GALVO, POLYGON, PUPIL, make_design
from my_designs.optos_slo.scan import PUPIL_POINTS, _measure, plan_scan
from system_design.lens_builder import validate
from system_design.lens_builder import _write_surface
from system_design.analysis import TracedRay, trace_normalized_rays


class PrescriptionTests(TestCase):
    def test_scanning_changes_facet_tilt_but_keeps_the_relay_and_pupil_fixed(self):
        nominal = validate(make_design()).prescription
        scanned = validate(make_design(3.0, -2.0)).prescription
        before, after = nominal.rows, scanned.rows
        for name, axis, angle in ((POLYGON, "tilt_x", 3.0), (GALVO, "tilt_y", -2.0)):
            index = nominal.names[name] - 1
            self.assertEqual(after[index].material, "MIRROR")
            self.assertAlmostEqual(getattr(after[index - 1], axis), 45.0 + angle)
            self.assertAlmostEqual(getattr(after[index + 1], axis), 45.0 - angle)
            self.assertAlmostEqual(getattr(after[index - 1], axis) +
                                   getattr(after[index + 1], axis), 90.0)

        self.assertEqual(tuple(row.thickness for row in before), tuple(row.thickness for row in after))
        self.assertEqual(sum(row.material == "MIRROR" for row in after), 3)

    def test_parent_conic_reflects_nominal_chief_to_f2_at_normal_incidence(self):
        checked = validate(make_design())
        index = checked.prescription.names[ELLIPSOID] - 1
        axis, mirror, pupil_frame = checked.prescription.rows[index-1:index+2]
        far, near = axis.thickness, -mirror.thickness
        angle = radians(axis.tilt_x)

        y = mirror.aperture.decenter_y
        z = y / (sin(angle) / cos(angle)) - far
        self.assertAlmostEqual(y*y + (1 + mirror.conic)*z*z - 2*mirror.radius*z, 0.0)

        normal_y, normal_z = y, (1 + mirror.conic)*z - mirror.radius
        length = hypot(normal_y, normal_z)
        normal_y, normal_z = normal_y / length, normal_z / length
        projection = sin(angle)*normal_y + cos(angle)*normal_z
        out_y = sin(angle) - 2*projection*normal_y
        out_z = cos(angle) - 2*projection*normal_z
        self.assertLess(out_z, 0.0)
        self.assertAlmostEqual(y + out_y * (-near - z) / out_z, 0.0)
        self.assertAlmostEqual(pupil_frame.tilt_x, degrees(atan2(out_y, -out_z)))
        self.assertEqual(checked.prescription.image_name, PUPIL)

    def test_tuning_moves_lens_2_without_moving_f1_or_f2(self):
        rows = validate(make_design()).prescription.rows
        shifted = validate(make_design(relay_lens_2_shift_mm=1.0)).prescription.rows
        changes = {row.name: new.thickness - row.thickness for row, new in zip(rows, shifted)
                   if new.thickness != row.thickness}
        self.assertEqual(changes, {"4f common focal plane": -1.0, "4f lens 2 (f=40) back": 1.0})
        self.assertLess(rows[4].thickness, 0.0)
        self.assertLess(rows[4].radius, 0.0)
        self.assertEqual(len(plan_scan((-3, 0, 3), (-3, 0, 3))), 9)

    def test_ellipse_aperture_is_written_in_parent_coordinates(self):
        optical = next(row for row in validate(make_design()).prescription.rows if row.name == ELLIPSOID)
        circle = SimpleNamespace()
        settings = SimpleNamespace(_S_CircularAperture=circle)
        data = Mock()
        data.CreateApertureTypeSettings.return_value = settings
        lde_row = SimpleNamespace(ApertureData=data)
        constants = SimpleNamespace(SurfaceApertureTypes=SimpleNamespace(CircularAperture="Circle"))

        _write_surface(lde_row, optical, constants)

        data.CreateApertureTypeSettings.assert_called_once_with("Circle")
        data.ChangeApertureTypeSettings.assert_called_once_with(settings)
        self.assertEqual(circle.MaximumRadius, optical.aperture.radius)
        self.assertEqual(circle.ApertureYDecenter, optical.aperture.decenter_y)


class ScanReportTests(TestCase):
    def test_batch_trace_returns_status_and_closes_the_tool(self):
        api = Mock()
        api.ReadNextResult.side_effect = [
            (True, 1, 0, 0, 0.3, 0.2, 0.0, 0.0, 0.0, -1.0, 0, 0, 0, 0, 1),
            (True, 2, 0, 14, 0.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0, 0, 0, 0, 0),
        ]
        tool = Mock()
        tool.CreateNormUnpol.return_value = api
        session = SimpleNamespace(tools=Mock())
        session.tools.OpenBatchRayTrace.return_value = tool
        constants = SimpleNamespace(RaysType=SimpleNamespace(Real="Real"), OPDMode=SimpleNamespace(None_="None"))
        zospy = SimpleNamespace(constants=SimpleNamespace(Tools=SimpleNamespace(RayTrace=constants)))

        with patch.dict("sys.modules", zospy=zospy):
            chief, blocked = trace_normalized_rays(session, 16, [(0.0, 0.0), (0.0, 0.5)], 1)

        self.assertTrue(chief.valid)
        self.assertEqual((chief.x, chief.y, chief.n), (0.3, 0.2, -1.0))
        self.assertFalse(blocked.valid)
        self.assertEqual(blocked.vignetted_at, 14)
        tool.Close.assert_called_once_with()

    def test_failed_rays_do_not_look_like_centred_intercepts(self):
        at_f1 = TracedRay(0, 0, 0.02, 0.0, 0.0, 0.0, 1.0)
        chief = TracedRay(-14, 0, 0.0, 0.0, 0.0, 0.0, -1.0)
        inside = TracedRay(0, 0, 0.5, 0.0, 0.0, 0.0, -1.0)
        outside = TracedRay(0, 0, 2.5, 0.0, 0.0, 0.0, -1.0)
        vignetted = TracedRay(0, 14, 0.0, 0.0, 0.0, 0.0, -1.0)
        result = _measure(3, -3, at_f1, [chief, inside, outside, vignetted])

        self.assertIsNone(result.pupil_walk_mm)
        self.assertEqual(result.chief_error_code, -14)
        self.assertEqual(result.valid_rays, 2)
        self.assertEqual(result.pupil_pass_fraction, 0.25)
        self.assertEqual(result.footprint_rms_radius_mm, 1.0)
        self.assertEqual(len(PUPIL_POINTS), 81)
