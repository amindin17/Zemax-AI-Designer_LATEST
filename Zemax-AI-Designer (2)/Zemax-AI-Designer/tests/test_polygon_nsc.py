"""Check the physical wheel and finite-conjugate slit imaging offline."""

import math
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from my_designs import polygon_scanner as design
from system_design.session import ZemaxSession, ZemaxSessionError


class PolygonDesignTests(unittest.TestCase):
    def test_rotating_wheel_moves_each_facet_about_the_hub(self):
        hub0, *facets0 = design.polygon(0.0)
        hub2, *facets2 = design.polygon(2.0)
        self.assertEqual(len(facets0), design.POLYGON_FACETS)
        self.assertEqual(facets0, facets2)
        self.assertEqual(hub0.position, hub2.position)
        self.assertEqual(hub2.tilt_y, 2.0)
        for facet in facets2:
            x, _, z = facet.position
            self.assertEqual(facet.reference, hub2.name)
            self.assertAlmostEqual(math.hypot(x, z), design.POLYGON_APOTHEM)

        x, _, z = facets2[0].position
        hub_x, _, hub_z = hub2.position
        self.assertAlmostEqual(hub_x + x, 0.0)
        self.assertAlmostEqual(hub_z + z, 0.0)
        tilt = math.radians(hub2.tilt_y)
        moved_x = hub_x + x * math.cos(tilt) + z * math.sin(tilt)
        moved_z = hub_z - x * math.sin(tilt) + z * math.cos(tilt)
        self.assertNotAlmostEqual(moved_x, 0.0)
        self.assertAlmostEqual(math.hypot(moved_x - hub_x, moved_z - hub_z),
                               design.POLYGON_APOTHEM)
        self.assertEqual(sum(obj.material == "ABSORB" for obj in design.slit()), 4)

    def test_configurations_target_only_the_hub_and_return_to_the_first_pose(self):
        angles = design.POLYGON_ANGLES_DEG
        cells = {n: SimpleNamespace() for n in range(1, len(angles) + 1)}
        operand = Mock()
        operand.GetOperandCell.side_effect = cells.__getitem__
        mce = SimpleNamespace(
            NumberOfOperands=1, CurrentConfiguration=1, AddConfiguration=Mock(return_value=True),
            GetOperandAt=Mock(return_value=operand),
        )
        hub = SimpleNamespace(ObjectNumber=2, TiltAboutY=0.0)

        def activate(number):
            mce.CurrentConfiguration = number
            hub.TiltAboutY = cells[number].DoubleValue

        mce.SetCurrentConfiguration = Mock(side_effect=activate)
        design.configure_wheel(mce, hub, "NPOS", angles)

        operand.ChangeType.assert_called_once_with("NPOS")
        self.assertEqual((operand.Param1, operand.Param2, operand.Param3), (1, 2, 5))
        self.assertEqual(tuple(cell.DoubleValue for cell in cells.values()), angles)
        self.assertEqual(mce.AddConfiguration.call_count, len(angles) - 1)
        self.assertEqual(mce.CurrentConfiguration, 1)
        self.assertEqual(hub.TiltAboutY, angles[0])

    def test_editor_writes_facet_in_hub_coordinates(self):
        hub, facet, *_ = design.polygon(2.0)
        rows = [Mock(), Mock()]

        class Editor:
            @property
            def NumberOfObjects(self):
                return 1
            def GetObjectAt(self, number):
                return rows[number - 1]
            def InsertNewObjectAt(self, number):
                return rows[number - 1]

        object_types = SimpleNamespace(NullObject="Null Object", Rectangle="Rectangle")
        numbers = design.write_components(Editor(), object_types, [hub, facet])
        self.assertEqual(numbers, {hub.name: 1, facet.name: 2})
        self.assertEqual(rows[1].RefObject, numbers[hub.name])
        self.assertAlmostEqual(rows[1].XPosition, facet.position[0])
        self.assertAlmostEqual(rows[1].ZPosition, facet.position[2])
        self.assertEqual(rows[0].TiltAboutY, 2.0)

    def test_thick_lenses_image_the_slit_with_two_times_magnification(self):
        components = design.make_components()
        lens1, lens2, objective, detector = components[-4:]

        # Trace two paraxial basis rays from the slit through the unfolded
        # bench. A unit height should image to 2 mm, a unit slope to zero.
        def trace(height, slope):
            gap = design.FOLD_X - design.SLIT_X + lens1.position[2]
            for lens in (lens1, lens2, objective):
                height += gap * slope
                thickness = lens.parameters["Thickness"]
                radius1, radius2 = lens.parameters["Radius1"], lens.parameters["Radius2"]
                slope -= height * (design.DESIGN_INDEX - 1.0) / radius1
                height += thickness * slope / design.DESIGN_INDEX
                slope -= height * (1.0 - design.DESIGN_INDEX) / radius2
                next_object = {lens1.name: lens2, lens2.name: objective,
                               objective.name: detector}[lens.name]
                gap = next_object.position[2] - lens.position[2] - thickness
            return height + gap * slope

        self.assertAlmostEqual(trace(1.0, 0.0), 2.0)
        self.assertAlmostEqual(trace(0.0, 1.0), 0.0)

    def test_new_nonsequential_system_respects_unsaved_changes(self):
        session = ZemaxSession("extension")
        session.zos = object()
        reset = Mock()
        editor = object()
        session.oss = SimpleNamespace(Mode="Sequential", NeedsSave=True, new=reset, NCE=editor)
        session.oss.make_nonsequential = Mock(
            side_effect=lambda: setattr(session.oss, "Mode", "NonSequential"))
        with self.assertRaisesRegex(ZemaxSessionError, "unsaved changes"):
            session.new_nonsequential()
        reset.assert_not_called()
        session.oss.make_nonsequential.assert_not_called()

        session.oss.NeedsSave = False
        self.assertIs(session.new_nonsequential(), editor)
        reset.assert_called_once()
        session.oss.make_nonsequential.assert_called_once()
