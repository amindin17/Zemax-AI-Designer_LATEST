"""Offline checks for optics.py and the placement planner."""

import unittest
from types import SimpleNamespace
# ... existing code ...
from system_design.optics import (
    apochromat_triplet, catalog_lens, even_asphere_lens, fold_mirror, group, plano_convex,
    relay_doublet, right_angle_prism, scan_mirror, singlet,
)
# ... existing code ...
from system_design.interrupt import _plan, place
from system_design.optics import (
    apochromat_triplet, even_asphere_lens, fold_mirror, group, plano_convex,
    relay_doublet, right_angle_prism, scan_mirror, singlet,
)



def row(comment="", thickness=0.0, material=""):
    return SimpleNamespace(Comment=comment, Thickness=thickness, Material=material)


class FakeLDE:
    def __init__(self, rows):
        self.rows = rows

    @property
    def NumberOfSurfaces(self):
        return len(self.rows)

    def GetSurfaceAt(self, index):
        return self.rows[index]


RELAY = FakeLDE([row("object", 38.3), row("stop", 0.0), row("lens front", 5.0, "N-BK7"),
                 row("lens back", 40.0), row("Fourier plane", 40.0), row("image")])


class OpticsTests(unittest.TestCase):
    def test_parts_report_length_and_reflection(self):
        self.assertEqual(singlet(focal_length=50, thickness=4).length_mm, 4.0)
        self.assertTrue(fold_mirror().reflects)
        self.assertAlmostEqual(plano_convex(100).rows[0].radius, 51.68)
        self.assertEqual(len(apochromat_triplet().rows), 4)

    def test_flipped_doublet_matches_the_second_lens_in_the_relay_file(self):
        flipped = relay_doublet().flipped()
        self.assertAlmostEqual(flipped.rows[0].radius, 1 / 5.010173686029e-03)
        self.assertAlmostEqual(flipped.rows[1].radius, 1 / 1.204340478086e-02)
        self.assertAlmostEqual(flipped.rows[2].radius, -1 / 3.28612171208e-03)
        self.assertEqual([r.material for r in flipped.rows], ["SF19", "SK11", ""])
        self.assertEqual([r.thickness for r in flipped.rows], [3.0, 7.0, 0.0])

    def test_group_and_asphere(self):
        relay = group(relay_doublet(), 50, relay_doublet().flipped())
        self.assertAlmostEqual(relay.length_mm, 70.0)
        with self.assertRaisesRegex(ValueError, "for lenses"):
            group(singlet(focal_length=50), 10, fold_mirror())
        front = even_asphere_lens().rows[0]
        self.assertEqual(front.kind, "even_asphere")
        self.assertAlmostEqual(front.coefficients[1], -1.50709699686e-05)

    def test_scan_mirror_splits_the_scan_angle(self):
        tilt_in, _, tilt_out = scan_mirror(2.0).rows
        self.assertEqual((tilt_in.tilt_x, tilt_out.tilt_x), (47.0, 43.0))

    def test_fold_mirror_is_centred_and_points_backwards(self):
        step = _plan(RELAY, place(fold_mirror(45), before="Fourier plane"))
        self.assertEqual(step.index, 4)
        self.assertAlmostEqual(step.previous_thickness, 20.0)
        self.assertAlmostEqual(step.rows[-1].thickness, -20.0)

    def test_prism_keeps_the_total_path(self):
        step = _plan(RELAY, place(right_angle_prism(face=20), before=4))
        self.assertAlmostEqual(step.previous_thickness, 10.0)
        self.assertAlmostEqual(step.rows[0].thickness, 10.0)
        self.assertAlmostEqual(step.rows[3].thickness, -10.0)
        self.assertAlmostEqual(step.rows[-1].thickness, -10.0)

    def test_lens_keeps_later_surfaces_in_place(self):
        step = _plan(RELAY, place(singlet(focal_length=50, thickness=4), before=4, gap_before=10))
        self.assertAlmostEqual(step.previous_thickness + 4 + step.rows[-1].thickness, 40.0)

    def test_too_long_lens_is_refused(self):
        with self.assertRaisesRegex(ValueError, "does not fit"):
            _plan(RELAY, place(singlet(focal_length=50, thickness=4), before=4, gap_before=38))

    def test_lens_after_a_mirror_is_turned_round(self):
        folded = FakeLDE([row("object", 1e10), row("stop", 10.0), row("m", -30.0, "MIRROR"),
                          row("plane", -30.0), row("image")])
        # ... existing code ...
        step = _plan(folded, place(singlet(focal_length=50), before=4))
        self.assertLess(step.rows[0].radius, 0)
        self.assertLess(step.previous_thickness, 0)

    def test_turn_direction_is_kept_after_a_mirror(self):
        self.assertEqual(fold_mirror(turn="+y").rows[0].tilt_x, 45.0)
        self.assertEqual(fold_mirror(turn="-y").rows[0].tilt_x, -45.0)
        self.assertEqual(fold_mirror(turn="+x").rows[0].tilt_y, -45.0)
        folded = FakeLDE([row("object", 1e10), row("stop", 10.0), row("m", -30.0, "MIRROR"),
                          row("plane", -30.0), row("image")])
        step = _plan(folded, place(fold_mirror(turn="+y"), before=4))
        self.assertEqual((step.rows[0].tilt_x, step.rows[2].tilt_x), (-45.0, -45.0))

    def test_catalog_lens_flips_and_must_be_looked_up(self):
        lens = catalog_lens("THORLABS", "LA1050")
        self.assertEqual(lens.flipped().catalog, ("THORLABS", "LA1050", True))
        with self.assertRaisesRegex(ValueError, "looked up"):
            _plan(RELAY, place(lens, before=4))
        with self.assertRaisesRegex(ValueError, "group"):
            group(lens, 10, singlet(focal_length=50))


# ... existing code ...

if __name__ == "__main__":
    unittest.main()