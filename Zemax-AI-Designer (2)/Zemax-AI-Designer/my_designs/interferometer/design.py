"""Dual-wavelength Michelson interferometer with a galvo and a coherent camera."""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from system_design.nsc import Component, rectangle, write_components
from system_design.session import ZemaxSession
from system_design.settings import set_wavelengths

# Dimensions are in mm except for the explicitly marked micrometre settings.
WAVELENGTHS_UM = (0.850, 1.300)
GLASS = "N-BK7"
SOURCE_X = -25.0
BEAM_HALF_X = 1.4
BEAM_HALF_Y = 1.0
SPLITTER_Z = 32.0
SPLITTER_THICKNESS_MM = 0.5
SAMPLE_FRONT_Z = 50.0
SAMPLE_THICKNESS_MM = 1.0
REFERENCE_X = 18.0
REFERENCE_CARRIER_DEG = 0.055
CAMERA_X = -24.0
CAMERA_HALF_X = 2.8
CAMERA_HALF_Y = 1.4

GALVO_ANGLES_DEG = (-0.15, -0.075, 0.075, 0.15)  # mechanical
SAMPLE_SHIFTS_UM = (-0.30, -0.15, 0.15, 0.30)
THICKNESS_CHANGES_UM = (-0.30, -0.15, 0.15, 0.30)
ANALYSIS_RAYS = 240_000

DEFAULT_OUTPUT = Path("output/interferometer_nsc.zmx")

SOURCE = "Collimated laser"
GALVO = "Scan galvo"
SPLITTER = "50/50 plate splitter"
SAMPLE = "Transparent sample"
REFERENCE = "Reference mirror"
CAMERA = "Fringe camera"


@dataclass(frozen=True)
class ScanState:
    """One wavelength and one fixed pose for the optical bench."""

    experiment: str = "nominal"
    wave_number: int = 1
    galvo_deg: float = 0.0
    sample_shift_um: float = 0.0
    thickness_change_um: float = 0.0

    @property
    def wavelength_um(self) -> float:
        return WAVELENGTHS_UM[self.wave_number - 1]

    @property
    def external_angle_deg(self) -> float:
        # The galvo deflects the beam by twice its mechanical angle.
        # Transmission through the parallel splitter leaves this angle intact.
        return 2.0 * self.galvo_deg

    @property
    def sample_front_mm(self) -> float:
        return SAMPLE_FRONT_Z + self.sample_shift_um / 1000

    @property
    def sample_thickness_mm(self) -> float:
        return SAMPLE_THICKNESS_MM + self.thickness_change_um / 1000


def make_configurations() -> list[ScanState]:
    """Vary angle, Z and thickness in separate groups at each wavelength."""
    states = []
    for number in range(1, len(WAVELENGTHS_UM) + 1):
        base = ScanState(wave_number=number)
        states.append(base)
        states.extend(replace(base, experiment="angle", galvo_deg=angle)
                      for angle in GALVO_ANGLES_DEG)
        states.extend(replace(base, experiment="axial", sample_shift_um=shift)
                      for shift in SAMPLE_SHIFTS_UM)
        states.extend(replace(base, experiment="thickness", thickness_change_um=change)
                      for change in THICKNESS_CHANGES_UM)
    return states


def plate(name: str, z: float, tilt_y: float, thickness: float) -> Component:
    return Component(name, "StandardLens", (0.0, 0.0, z), {
        "Radius1": 0.0, "Radius2": 0.0, "Conic1": 0.0, "Conic2": 0.0,
        "Clear1": 8.0, "Clear2": 8.0, "Edge1": 8.0, "Edge2": 8.0,
        "Thickness": thickness,
    }, tilt_y=tilt_y, material=GLASS)


def make_components(state: ScanState) -> list[Component]:
    """Compute the six native NSC objects for this scan state."""
    values = (state.galvo_deg, state.sample_front_mm, state.sample_thickness_mm)
    if not all(math.isfinite(value) for value in values):
        raise ValueError("The galvo angle, sample position and thickness must be finite.")
    if state.sample_thickness_mm <= 0:
        raise ValueError("The sample plate needs a positive thickness.")
    if state.sample_front_mm <= SPLITTER_Z + SPLITTER_THICKNESS_MM:
        raise ValueError("The sample front must be downstream of the splitter plate.")
    if not 1 <= state.wave_number <= len(WAVELENGTHS_UM):
        raise ValueError("Choose one of the defined wavelength numbers.")

    return [
        Component(SOURCE, "SourceRectangle", (SOURCE_X, 0.0, 0.0), {
            "NumberOfLayoutRays": 12, "NumberOfAnalysisRays": ANALYSIS_RAYS,
            "Power": 1.0, "WaveNumber": state.wave_number,
            "XHalfWidth": BEAM_HALF_X, "YHalfWidth": BEAM_HALF_Y,
            "SourceDistance": 0.0, "CosineExponent": 0.0, "GaussGX": 0.0, "GaussGY": 0.0,
            "SourceX": 0.0, "SourceY": 0.0,
        }, tilt_y=90.0),
        rectangle(GALVO, (0.0, 0.0, 0.0), 5.0, 5.0, -45.0 + state.galvo_deg, "MIRROR"),
        plate(SPLITTER, SPLITTER_Z, -45.0, SPLITTER_THICKNESS_MM),
        plate(SAMPLE, state.sample_front_mm, 0.0, state.sample_thickness_mm),
        rectangle(REFERENCE, (REFERENCE_X, 0.0, SPLITTER_Z), 7.0, 7.0,
                  90.0 + REFERENCE_CARRIER_DEG, "MIRROR"),
        Component(CAMERA, "DetectorRectangle", (CAMERA_X, 0.0, SPLITTER_Z), {
            "XHalfWidth": CAMERA_HALF_X, "YHalfWidth": CAMERA_HALF_Y,
            "NumberXPixels": 280, "NumberYPixels": 84, "FrontOnly": 0,
            "DataType": 1, "PsfWaveNumber": 0, "Polarization": 2,
        }, tilt_y=-90.0, material="ABSORB"),
    ]


def configure_scans(mce, types, editor, numbers, states: list[ScanState]) -> None:
    """Write one native configuration for each experiment and wavelength."""
    for number in range(2, len(states) + 1):
        if not mce.AddConfiguration(False):
            raise RuntimeError(f"Could not create configuration {number}.")

    # NPAR controls source wavelength (parameter 4) or plate thickness
    # (parameter 5). NPOS controls tilt Y (position 5) or Z (position 3).
    columns = [
        (types.NPAR, SOURCE, 4, [state.wave_number for state in states]),
        (types.NPOS, GALVO, 5, [-45.0 + state.galvo_deg for state in states]),
        (types.NPOS, SAMPLE, 3, [state.sample_front_mm for state in states]),
        (types.NPAR, SAMPLE, 5, [state.sample_thickness_mm for state in states]),
    ]
    for number, (kind, name, parameter, values) in enumerate(columns, start=1):
        row = mce.GetOperandAt(number) if number <= mce.NumberOfOperands else mce.AddOperand()
        if not row.ChangeType(kind):
            raise RuntimeError(f"Could not configure {name} (parameter {parameter}).")
        row.Param1 = 1  # pure NSC group
        row.Param2 = numbers[name]
        row.Param3 = parameter
        for configuration, value in enumerate(values, start=1):
            row.GetOperandCell(configuration).DoubleValue = float(value)

    source = editor.GetObjectAt(numbers[SOURCE])
    galvo = editor.GetObjectAt(numbers[GALVO])
    sample = editor.GetObjectAt(numbers[SAMPLE])
    for number, state in enumerate(states, start=1):
        mce.SetCurrentConfiguration(number)
        actual = (source.ObjectData.WaveNumber, galvo.TiltAboutY,
                  sample.ZPosition, sample.ObjectData.Thickness)
        expected = (state.wave_number, -45.0 + state.galvo_deg,
                    state.sample_front_mm, state.sample_thickness_mm)
        if mce.CurrentConfiguration != number or not all(
            math.isclose(found, wanted, abs_tol=1e-8) for found, wanted in zip(actual, expected)
        ):
            raise RuntimeError(f"Configuration {number} has values {actual}. Expected {expected}.")
    mce.SetCurrentConfiguration(1)
    if mce.CurrentConfiguration != 1:
        raise RuntimeError("Could not restore configuration 1.")


def trace(session, editor, detector_number: int) -> float:
    """Trace split rays and read the camera's total incoherent flux."""
    tool = session.tools.OpenNSCRayTrace()
    if tool is None:
        raise RuntimeError("Close the active OpticStudio tool before starting NSC Ray Trace.")
    try:
        tool.ClearDetectors(0)
        tool.UsePolarization = True
        tool.SplitNSCRays = True
        tool.ScatterNSCRays = False
        tool.IgnoreErrors = False
        tool.SaveRays = False
        tool.RunAndWaitForCompletion()
        if not tool.Succeeded:
            raise RuntimeError("The split-ray trace did not complete successfully.")
        ok, flux = editor.GetDetectorData(detector_number, 0, 0, 0.0)
        if not ok or not math.isfinite(flux) or flux <= 0.0:
            raise RuntimeError("The camera measured no valid flux. Check both returns in NSC 3D Layout.")
        return float(flux)
    finally:
        tool.Close()


def show_camera(session, analysis_types, detector_number: int) -> None:
    analyses = session.oss.Analyses
    viewer = analyses.New_Analysis(analysis_types.AnalysisIDM.DetectorViewer)
    settings = viewer.GetSettings()
    settings.Detector.SetDetectorNumber(detector_number)
    settings.ShowAs = analysis_types.DetectorViewerShowAsTypes.FalseColor
    settings.DataType = analysis_types.DetectorViewerShowDataTypes.CoherentIrradiance
    viewer.ApplyAndWaitForCompletion()
    viewer.Release()


def build(states: list[ScanState], output: Path, mode: str) -> None:
    # Validate every pose before changing the active OpticStudio system.
    for state in states:
        make_components(state)
    with ZemaxSession(mode) as session:
        import zospy as zp

        editor = session.new_nonsequential()
        session.system_data.Units.LensUnits = zp.constants.SystemData.ZemaxSystemUnits.Millimeters
        session.system_data.TitleNotes.Title = "Dual-wavelength reflection interferometer"
        set_wavelengths(session, WAVELENGTHS_UM)
        numbers = write_components(editor, zp.constants.Editors.NCE.ObjectType, make_components(states[0]))

        splitter = editor.GetObjectAt(numbers[SPLITTER])
        splitter.CoatScatterData.GetFaceData(1).Coating = "I.50"
        splitter.CoatScatterData.GetFaceData(2).Coating = "AR"
        polarisation = editor.GetObjectAt(numbers[SOURCE]).SourcesData
        polarisation.RandomPolarization = False
        polarisation.Jy = 1.0
        polarisation.Jx = 0.0
        polarisation.XPhase, polarisation.YPhase = 0.0, 0.0
        camera = editor.GetObjectAt(numbers[CAMERA])
        camera.TypeData.UsePixelInterpolation = True
        camera.TypeData.NormalizeCoherentPower = False

        configure_scans(session.oss.MCE, zp.constants.Editors.MCE.MultiConfigOperandType,
                        editor, numbers, states)
        session.save(output)
        print(f"Saved {output}", flush=True)
        flux = trace(session, editor, numbers[CAMERA])
        print(f"Configuration 1 camera flux {flux:.5g} (incoherent camera signal).")
        if mode == "extension":
            try:
                show_camera(session, zp.constants.Analysis, numbers[CAMERA])
            except Exception as exc:
                print(f"Open Detector Viewer for {CAMERA} and select Coherent Irradiance: {exc}",
                      file=sys.stderr)


def preview(states: list[ScanState]) -> None:
    """Show every pose and validate its geometry before a live build."""
    print("Config  Scan         Wave [nm]   Galvo [deg]   Sample angle [deg]   ΔZ [µm]   Thickness [mm]")
    for index, state in enumerate(states, start=1):
        make_components(state)
        print(f"{index:6d}  {state.experiment:11s} {1000*state.wavelength_um:9.0f}"
              f" {state.galvo_deg:13.3f} {state.external_angle_deg:20.3f} "
              f"{state.sample_shift_um:9.3f} {state.sample_thickness_mm:16.6f}")


if __name__ == "__main__":
    from system_design.__main__ import main

    raise SystemExit(main(["build", "interferometer", *sys.argv[1:]]))
