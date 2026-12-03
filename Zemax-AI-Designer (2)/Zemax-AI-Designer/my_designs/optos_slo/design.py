"""Forward illumination model of a dual-scanner laser ophthalmoscope.

Collimated laser -> polygon facet -> 4f relay -> galvo at F1 ->
off-axis ellipsoidal mirror -> eye pupil at F2.
"""

from dataclasses import replace
from math import atan2, cos, degrees, isfinite, radians, sin, sqrt

from system_design.lens_builder import (
    CircularAperture,
    Design,
    biconvex_focal_distance,
    biconvex_lens,
    coordinate_break,
    dummy,
    run,
    stop,
    surface,
)

# Distances in mm, wavelength in µm, scanner inputs in mechanical degrees.
WAVELENGTH_UM = 0.532
BEAM_DIAMETER_MM = 2.0
LASER_TO_POLYGON_MM = 25.0
POLYGON_DEG = 0.0
GALVO_DEG = 0.0
SCANNER_CLEAR_RADIUS_MM = 5.0

RELAY_FOCAL_LENGTH_MM = 40.0
RELAY_LENS_THICKNESS_MM = 5.0
RELAY_GLASS = "N-BK7"
RELAY_DESIGN_INDEX = 1.51947  # N-BK7 near 532 nm
RELAY_CLEAR_RADIUS_MM = 10.0

F1_TO_VERTEX_MM = 140.0  # F1 is the centre of the horizontal galvo
F2_TO_VERTEX_MM = 60.0
ELLIPSOID_OFF_AXIS_DEG = 25.0  # Chief-ray angle at F1 from the parent axis
ELLIPSOID_CLEAR_RADIUS_MM = 25.0  # In the parent's local XY plane
EYE_PUPIL_DIAMETER_MM = 4.0  # Used as the test aperture in the pupil report

POLYGON = "Vertical polygon facet"
RELAY_FOCAL_PLANE = "4f common focal plane"
GALVO = "Horizontal galvo (F1)"
ELLIPSOID = "Off-axis ellipsoidal mirror"
PUPIL = "Eye pupil (F2)"


def _scanner(name, axis, mechanical_deg, outgoing_gap):
    """Apply equal and opposite scan increments to the nominal fold breaks."""
    if not isfinite(mechanical_deg) or abs(mechanical_deg) >= 45.0:
        raise ValueError(f"{name} needs a mechanical angle strictly between -45 and 45 degrees.")
    tilt = f"tilt_{axis}"
    return [
        coordinate_break(name=f"{name} tilt in", **{tilt: 45.0 + mechanical_deg}),
        surface(material="MIRROR", name=name,
                aperture=CircularAperture(SCANNER_CLEAR_RADIUS_MM)),
        coordinate_break(name=f"{name} tilt out", thickness=outgoing_gap,
                         **{tilt: 45.0 - mechanical_deg}),
    ]


def _relay_lens(name, gap_after):
    rows = biconvex_lens(
        RELAY_FOCAL_LENGTH_MM,
        center_thickness=RELAY_LENS_THICKNESS_MM,
        material=RELAY_GLASS,
        air_after=gap_after,
        design_index=RELAY_DESIGN_INDEX,
        name=name,
    )
    # The relay is between reflections 1 and 2. Reverse sag and spacing
    # because light propagates along local -Z in this part of the system.
    clear_aperture = CircularAperture(RELAY_CLEAR_RADIUS_MM)
    return [
        replace(row, radius=-row.radius, thickness=-row.thickness, aperture=clear_aperture)
        for row in rows
    ]


def _pupil_transfer():
    """Set the parent ellipsoid, select its used patch, and orient the F2 plane."""
    far, near = F1_TO_VERTEX_MM, F2_TO_VERTEX_MM
    if not 0.0 < near < far or not isfinite(far):
        raise ValueError("The parent needs finite vertex distances with 0 < F2 < F1.")
    if not 0.0 < ELLIPSOID_OFF_AXIS_DEG < 90.0:
        raise ValueError("The F1 chief-ray angle must be between 0 and 90 degrees.")
    angle = radians(ELLIPSOID_OFF_AXIS_DEG)
    radius = -2.0 * far * near / (far + near)
    conic = -((far - near) / (far + near)) ** 2

    # The central ray starts at F1 in the parent coordinates. The sum of
    # distances F1 -> patch -> F2 is far + near.
    distance = 2.0 * far * near / (far + near - (far - near) * cos(angle))
    patch_y = distance * sin(angle)
    patch_z = distance * cos(angle) - far
    aperture = CircularAperture(ELLIPSOID_CLEAR_RADIUS_MM, decenter_y=patch_y)
    if patch_y + aperture.radius >= sqrt(far * near) or patch_z <= -near:
        raise ValueError("The ellipsoid patch must fit on the parent sag with F2 behind it "
                         "along local -Z. Reduce the off-axis angle or clear radius.")

    # The next surface origin is F2. Its local -Z follows the nominal
    # reflected chief ray, so the eye pupil plane is normal to that ray.
    pupil_tilt = degrees(atan2(-patch_y, near + patch_z))
    return [
        coordinate_break(tilt_x=ELLIPSOID_OFF_AXIS_DEG, thickness=far,
                         name="Ellipsoid parent axis from F1"),
        surface(radius=radius, conic=conic, material="MIRROR", thickness=-near,
                name=ELLIPSOID, aperture=aperture),
        coordinate_break(tilt_x=pupil_tilt, name="Eye pupil orientation"),
    ]


def make_design(polygon_deg: float = 0.0, galvo_deg: float = 0.0, *,
                relay_lens_2_shift_mm: float = 0.0) -> Design:
    """Build a prescription for one fixed pair of mechanical scanner angles."""
    vertex_focus = biconvex_focal_distance(RELAY_FOCAL_LENGTH_MM,
                                          RELAY_LENS_THICKNESS_MM,
                                          RELAY_DESIGN_INDEX)
    # Move lens 2 while keeping both scanner pivots and the eye fixed.
    before_lens_2 = vertex_focus + relay_lens_2_shift_mm
    after_lens_2 = vertex_focus - relay_lens_2_shift_mm
    if not (isfinite(before_lens_2) and isfinite(after_lens_2)
            and before_lens_2 > 0.0 and after_lens_2 > 0.0):
        raise ValueError("The relay lens 2 shift must leave positive air gaps on both sides.")

    return Design(
        title=f"Dual-scanner SLO (polygon {polygon_deg:+g} deg, galvo {galvo_deg:+g} deg)",
        aperture_type="epd",
        aperture_value=BEAM_DIAMETER_MM,
        fields=[(0.0, 0.0)],
        wavelengths_um=[WAVELENGTH_UM],
        surfaces=[
            stop(thickness=LASER_TO_POLYGON_MM, name="Collimated laser launch"),
            _scanner(POLYGON, "x", polygon_deg, -vertex_focus),
            _relay_lens("4f lens 1", vertex_focus),
            dummy(thickness=-before_lens_2, name=RELAY_FOCAL_PLANE),
            _relay_lens("4f lens 2", after_lens_2),
            _scanner(GALVO, "y", galvo_deg, 0.0),
            _pupil_transfer(),
        ],
        image_name=PUPIL,
        ray_check_at=[POLYGON, RELAY_FOCAL_PLANE, GALVO, ELLIPSOID, PUPIL],
        layout="3d",
        save_as="output/optos_slo.zmx",
    )


design = make_design(POLYGON_DEG, GALVO_DEG)

if __name__ == "__main__":
    raise SystemExit(run(design))
