"""Pure NSC example: laser, polygon, slit, fold, 4f relay and 2× slit image."""

from __future__ import annotations

import math
import sys
from pathlib import Path

from system_design.nsc import Component, rectangle, write_components
from system_design.session import ZemaxSession
from system_design.settings import set_wavelengths
from system_design.surfaces import biconvex_focal_distance, biconvex_lens

# All dimensions are in mm and angles are in degrees.
WAVELENGTH_UM = 0.532
BEAM_DIAMETER = 2.0
LASER_Z = -30.0
ANALYSIS_RAYS = 20_000

POLYGON_FACETS = 8
POLYGON_APOTHEM = 10.0
POLYGON_HEIGHT = 8.0
# Configuration 1 is the centre position. Edit this list for your scan.
POLYGON_ANGLES_DEG = (0.0, -2.0, 2.0, -4.0, 4.0)
SLIT_X = 25.0
SLIT_LENGTH = 8.0  # along global Z, the scan direction at the slit
SLIT_WIDTH = 1.0   # along global Y
SLIT_PLATE_SIZE = 30.0
FOLD_X = 50.0

RELAY_FOCAL_LENGTH = 40.0
OBJECTIVE_FOCAL_LENGTH = 30.0
OBJECTIVE_MAGNIFICATION = 2.0  # absolute image-to-object height ratio
LENS_THICKNESS = 5.0
LENS_CLEAR_RADIUS = 10.0
GLASS = "N-BK7"
DESIGN_INDEX = 1.51947
SOURCE_POWER = 1.0  # normalisation for the detector report
DEFAULT_OUTPUT = Path("output/polygon_nsc.zmx")

HUB_NAME = "Polygon hub"
DETECTOR_NAME = "Slit image detector"
NSC_SURFACE = 1  # NSC group number in a pure non-sequential system
NPOS_TILT_Y = 5


def polygon(angle_deg: float) -> list[Component]:
    # The hub sits on the rotation axis. All facet positions and tilts are
    # constant in its local frame, so a single hub tilt drives the wheel.
    offset = POLYGON_APOTHEM / math.sqrt(2)
    hub = Component(HUB_NAME, "NullObject", (-offset, 0.0, offset), {}, tilt_y=angle_deg)
    half_width = POLYGON_APOTHEM * math.tan(math.pi / POLYGON_FACETS)
    objects = [hub]
    for index in range(POLYGON_FACETS):
        angle = 135.0 + index * 360.0 / POLYGON_FACETS
        angle = (angle + 180.0) % 360.0 - 180.0
        theta = math.radians(angle)
        position = (POLYGON_APOTHEM * math.sin(theta),
                    0.0, POLYGON_APOTHEM * math.cos(theta))
        objects.append(rectangle(f"Polygon facet {index + 1}", position,
                                 half_width, POLYGON_HEIGHT / 2, angle, "MIRROR",
                                 reference=HUB_NAME))
    return objects


def slit() -> list[Component]:
    """Four absorbing blades around an open rectangular window."""
    outer = SLIT_PLATE_SIZE / 2
    width, length = SLIT_WIDTH / 2, SLIT_LENGTH / 2
    if not (0 < width < outer and 0 < length < outer):
        raise ValueError("The slit width and length must fit inside the plate.")
    blades = []
    for sign in (-1, 1):
        blades.append(rectangle(
            f"Slit end {sign:+d}", (SLIT_X, 0.0, sign * (outer + length) / 2),
            (outer - length) / 2, outer, 90.0, "ABSORB"))
        blades.append(rectangle(
            f"Slit side {sign:+d}", (SLIT_X, sign * (outer + width) / 2, 0.0),
            length, (outer - width) / 2, 90.0, "ABSORB"))
    return blades


def singlet(name, z, focal_length):
    front, back = biconvex_lens(focal_length, LENS_THICKNESS, GLASS,
                               design_index=DESIGN_INDEX)
    if not 0 < LENS_CLEAR_RADIUS < front.radius:
        raise ValueError(f"{name} needs a clear radius between zero and the surface radius.")
    sag = front.radius - math.sqrt(front.radius**2 - LENS_CLEAR_RADIUS**2)
    if 2 * sag >= LENS_THICKNESS:
        raise ValueError(f"{name} has no edge thickness. Reduce the clear radius.")
    return Component(name, "StandardLens", (FOLD_X, 0.0, z), {
        "Radius1": front.radius, "Radius2": back.radius, "Thickness": LENS_THICKNESS,
        "Conic1": 0.0, "Conic2": 0.0,
        "Clear1": LENS_CLEAR_RADIUS, "Clear2": LENS_CLEAR_RADIUS,
        "Edge1": LENS_CLEAR_RADIUS, "Edge2": LENS_CLEAR_RADIUS,
    }, material=GLASS)


def make_components(angle_deg: float = 0.0) -> list[Component]:
    """Compute a static wheel pose and a relay conjugate to the slit."""
    if not math.isfinite(angle_deg):
        raise ValueError("Use a finite polygon angle in mechanical degrees.")
    if POLYGON_FACETS < 3 or min(POLYGON_APOTHEM, POLYGON_HEIGHT, BEAM_DIAMETER) <= 0:
        raise ValueError("Use at least three facets and positive wheel and beam dimensions.")
    relay_bfd = biconvex_focal_distance(RELAY_FOCAL_LENGTH, LENS_THICKNESS, DESIGN_INDEX)
    objective_bfd = biconvex_focal_distance(OBJECTIVE_FOCAL_LENGTH, LENS_THICKNESS, DESIGN_INDEX)
    relay_1 = relay_bfd - (FOLD_X - SLIT_X)
    if not 0 < SLIT_X < FOLD_X or relay_1 <= 0:
        raise ValueError("Place the slit before the fold, with slit-to-fold shorter than the relay BFD.")
    relay_2 = relay_1 + LENS_THICKNESS + 2 * relay_bfd
    intermediate_image = relay_2 + LENS_THICKNESS + relay_bfd

    # A symmetric lens has the same front and back vertex focal distances.
    # For magnification magnitude m, the gaps beyond its focal planes
    # are f/m on the object side and f*m on the image side.
    magnification = OBJECTIVE_MAGNIFICATION
    if not math.isfinite(magnification) or magnification <= 0:
        raise ValueError("Use a positive finite objective magnification.")
    objective = intermediate_image + objective_bfd + OBJECTIVE_FOCAL_LENGTH / magnification
    image = objective + LENS_THICKNESS + objective_bfd + OBJECTIVE_FOCAL_LENGTH * magnification

    return [
        Component("Collimated laser", "SourceEllipse", (0.0, 0.0, LASER_Z), {
            "NumberOfLayoutRays": 80, "NumberOfAnalysisRays": ANALYSIS_RAYS,
            "Power": SOURCE_POWER, "WaveNumber": 1,
            "XHalfWidth": BEAM_DIAMETER / 2, "YHalfWidth": BEAM_DIAMETER / 2,
            "SourceDistance": 0.0, "CosineExponent": 0.0,
            "GaussGX": 0.0, "GaussGY": 0.0, "SourceX": 0.0, "SourceY": 0.0,
            "MinXHalfWidth": 0.0, "MinYHalfWidth": 0.0,
        }),
        *polygon(angle_deg),
        *slit(),
        rectangle("Fold mirror", (FOLD_X, 0.0, 0.0), 10.0, 8.0, -45.0, "MIRROR"),
        singlet("4f lens 1", relay_1, RELAY_FOCAL_LENGTH),
        singlet("4f lens 2", relay_2, RELAY_FOCAL_LENGTH),
        singlet(f"{magnification:g}x imaging objective", objective, OBJECTIVE_FOCAL_LENGTH),
        Component(DETECTOR_NAME, "DetectorRectangle", (FOLD_X, 0.0, image), {
            "XHalfWidth": 12.0, "YHalfWidth": 4.0,
            "NumberXPixels": 240, "NumberYPixels": 80, "FrontOnly": 0,
        }, material="ABSORB"),
    ]


def configure_wheel(mce, hub, npos_type, angles: tuple[float, ...]) -> None:
    """Build and verify one native OpticStudio configuration per wheel pose."""
    if len(angles) == 1:
        return

    for number in range(2, len(angles) + 1):
        if not mce.AddConfiguration(False):
            raise RuntimeError(f"OpticStudio could not add wheel configuration {number}.")

    # OpticStudio can supply an initial unused operand in a fresh system.
    operand = mce.GetOperandAt(1) if mce.NumberOfOperands else mce.AddOperand()
    if not operand.ChangeType(npos_type):
        raise RuntimeError("OpticStudio could not create the wheel's NPOS operand.")
    operand.Param1 = NSC_SURFACE
    operand.Param2 = hub.ObjectNumber
    operand.Param3 = NPOS_TILT_Y
    for number, angle in enumerate(angles, start=1):
        operand.GetOperandCell(number).DoubleValue = angle

    for number, angle in enumerate(angles, start=1):
        mce.SetCurrentConfiguration(number)
        actual = float(hub.TiltAboutY)
        if mce.CurrentConfiguration != number or abs(math.remainder(actual - angle, 360)) > 1e-7:
            raise RuntimeError(
                f"Wheel configuration {number} should set the hub to {angle:+g}°, got {actual:+g}°."
            )
    mce.SetCurrentConfiguration(1)
    if mce.CurrentConfiguration != 1:
        raise RuntimeError("OpticStudio could not return to wheel configuration 1.")


def detector_fraction(session, editor, detector_number: int) -> float:
    tool = session.tools.OpenNSCRayTrace()
    if tool is None:
        raise RuntimeError("Could not open NSC Ray Trace. Close any other running OpticStudio tool.")
    try:
        tool.ClearDetectors(0)
        tool.SplitNSCRays = False
        tool.ScatterNSCRays = False
        tool.UsePolarization = False
        tool.IgnoreErrors = False
        tool.SaveRays = False
        tool.RunAndWaitForCompletion()
        if not tool.Succeeded:
            raise RuntimeError("OpticStudio's NSC ray trace did not complete successfully.")
        # Pixel 0 and data 0 return total incoherent flux. The last argument
        # is the Python.NET placeholder for the API's out parameter.
        ok, flux = editor.GetDetectorData(detector_number, 0, 0, 0.0)
        if not ok or not math.isfinite(flux) or flux < 0.0:
            raise RuntimeError("OpticStudio returned invalid detector flux.")
        return float(flux) / SOURCE_POWER
    finally:
        tool.Close()


def _initial_pose(angles: tuple[float, ...]) -> list[Component]:
    if not angles or not all(math.isfinite(angle) for angle in angles):
        raise ValueError("Set at least one finite polygon angle.")
    return make_components(angles[0])


def preview(angles: tuple[float, ...]) -> None:
    """Print the wheel configurations and the first pose's object coordinates."""
    components = _initial_pose(angles)
    for number, angle in enumerate(angles, start=1):
        print(f"Configuration {number}: wheel {angle:+g} deg mechanical")
    print(" #  Object                         X [mm]    Y [mm]    Z [mm]  Tilt Y [deg]  Reference")
    for number, obj in enumerate(components, start=1):
        x, y, z = obj.position
        print(f"{number:2d}  {obj.name:29s}  {x:8.3f}  {y:8.3f}  {z:8.3f}  "
              f"{obj.tilt_y:12.3f}  {obj.reference or 'Global'}")


def build(angles: tuple[float, ...], output: Path, mode: str) -> None:
    """Save a native NSC lens and trace the first wheel position."""
    components = _initial_pose(angles)
    for number, angle in enumerate(angles, start=1):
        print(f"Configuration {number}: wheel {angle:+g} deg mechanical")

    with ZemaxSession(mode) as session:
        import zospy as zp

        editor = session.new_nonsequential()
        session.system_data.Units.LensUnits = zp.constants.SystemData.ZemaxSystemUnits.Millimeters
        session.system_data.TitleNotes.Title = "NSC polygon and slit"
        set_wavelengths(session, [WAVELENGTH_UM])
        numbers = write_components(editor, zp.constants.Editors.NCE.ObjectType, components)
        if len(angles) > 1:
            configure_wheel(session.oss.MCE, editor.GetObjectAt(numbers[HUB_NAME]),
                            zp.constants.Editors.MCE.MultiConfigOperandType.NPOS, angles)
        session.save(output)
        print(f"Saved non-sequential lens to {output}", flush=True)

        if mode == "extension":
            try:
                layout = session.oss.Analyses.New_Analysis(zp.constants.Analysis.AnalysisIDM.NSC3DLayout)
                layout.ApplyAndWaitForCompletion()
                layout.Release()
            except Exception as exc:
                print(f"Open NSC 3D Layout from the Analyze tab to inspect the wheel: {exc}",
                      file=sys.stderr)

        fraction = detector_fraction(session, editor, numbers[DETECTOR_NAME])
        print(f"Configuration 1 detected {fraction:.1%} of the normalised source flux at the slit image.")
        if fraction == 0.0:
            print("No rays reached the image. Inspect the wheel pose and apertures in the NSC layout.")


if __name__ == "__main__":
    from system_design.__main__ import main

    raise SystemExit(main(["build", "polygon_scanner", *sys.argv[1:]]))
