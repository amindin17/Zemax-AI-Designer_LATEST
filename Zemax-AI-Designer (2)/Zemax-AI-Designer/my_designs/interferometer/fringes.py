"""Predict camera fringes from plane waves and write CSV and plots without OpticStudio."""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass, replace
from pathlib import Path

from my_designs.interferometer.design import (
    BEAM_HALF_X,
    BEAM_HALF_Y,
    CAMERA_HALF_X,
    CAMERA_HALF_Y,
    WAVELENGTHS_UM,
    ScanState,
    make_components,
    make_configurations,
)
from system_design.nsc import Component
from system_design.report import write_rows


def bk7_index(wavelength_um: float) -> float:
    """SCHOTT N-BK7 Sellmeier equation, wavelength in micrometres."""
    squared = wavelength_um**2
    return math.sqrt(1 + sum(
        b * squared / (squared - c)
        for b, c in ((1.03961212, 0.00600069867), (0.231792344, 0.0200179144),
                     (1.01046945, 103.560653))
    ))


@dataclass(frozen=True)
class Ray:
    x: float
    z: float
    dx: float
    dz: float
    index: float = 1.0
    optical_path: float = 0.0


@dataclass(frozen=True)
class Plane:
    x: float
    z: float
    nx: float
    nz: float

    @classmethod
    def from_object(cls, obj: Component, *, back: bool = False) -> Plane:
        x, _, z = obj.position
        tilt = math.radians(obj.tilt_y)
        nx, nz = math.sin(tilt), math.cos(tilt)
        distance = obj.parameters["Thickness"] if back else 0.0
        return cls(x + distance*nx, z + distance*nz, nx, nz)

    def hit(self, ray: Ray) -> Ray:
        cosine = ray.dx*self.nx + ray.dz*self.nz
        if abs(cosine) < 1e-12:
            raise ValueError("A ray is parallel to the next plane.")
        distance = ((self.x - ray.x)*self.nx + (self.z - ray.z)*self.nz) / cosine
        if distance < -1e-9:
            raise ValueError("A ray cannot reach a surface in its forward direction.")
        return replace(ray, x=ray.x + distance*ray.dx, z=ray.z + distance*ray.dz,
                       optical_path=ray.optical_path + distance*ray.index)

    def reflect(self, ray: Ray) -> Ray:
        hit = self.hit(ray)
        projection = hit.dx*self.nx + hit.dz*self.nz
        return replace(hit, dx=hit.dx-2*projection*self.nx, dz=hit.dz-2*projection*self.nz)

    def transmit(self, ray: Ray, index: float) -> Ray:
        hit = self.hit(ray)
        cosine = hit.dx*self.nx + hit.dz*self.nz
        tangent = (hit.dx*self.nz - hit.dz*self.nx) * hit.index / index
        if abs(tangent) > 1.0:
            raise ValueError("The preview ray is totally internally reflected.")
        normal = math.copysign(math.sqrt(1 - tangent*tangent), cosine)
        return replace(hit, dx=normal*self.nx + tangent*self.nz,
                       dz=normal*self.nz - tangent*self.nx, index=index)


@dataclass(frozen=True)
class Beam:
    amplitude: float
    path_at_center: float
    slope: float
    left: float
    right: float


def _camera_returns(state: ScanState, x_offsets: tuple[float, ...]) -> tuple[Plane, list[tuple[Ray, ...]]]:
    source, galvo, splitter, sample, reference, camera = make_components(state)
    laser, scan, front, target, ref_mirror, detector = map(
        Plane.from_object, (source, galvo, splitter, sample, reference, camera))
    rear = Plane.from_object(splitter, back=True)
    target_back = Plane.from_object(sample, back=True)
    index = bk7_index(state.wavelength_um)

    def collect_sample(ray):
        inside = rear.transmit(ray, index)
        return detector.hit(rear.transmit(front.reflect(inside), 1.0))

    rays = []
    for offset in x_offsets:
        incoming = scan.reflect(Ray(laser.x + offset*laser.nz, laser.z - offset*laser.nx,
                                    laser.nx, laser.nz))
        reflected = ref_mirror.reflect(front.reflect(incoming))
        reference_ray = detector.hit(rear.transmit(front.transmit(reflected, index), 1.0))
        to_sample = rear.transmit(front.transmit(incoming, index), 1.0)
        sample_front = collect_sample(target.reflect(to_sample))
        inside_sample = target.transmit(to_sample, index)
        sample_back = collect_sample(target.transmit(target_back.reflect(inside_sample), 1.0))
        rays.append((reference_ray, sample_front, sample_back))

    return detector, rays


def camera_beams(state: ScanState) -> tuple[Beam, Beam, Beam]:
    """Reference, sample front and first sample back return, at the camera."""
    detector, rays = _camera_returns(state, (0.0, -BEAM_HALF_X, BEAM_HALF_X))
    index = bk7_index(state.wavelength_um)
    angle = math.radians(state.external_angle_deg)
    cosine = math.cos(angle)
    internal_cosine = math.sqrt(1 - (math.sin(angle)/index)**2)
    reflection = (cosine - index*internal_cosine) / (cosine + index*internal_cosine)
    # Each beam makes one reflection and one transmission at the ideal 50/50
    # splitter. The back-surface return also crosses the sample front twice.
    amplitudes = (-0.5, 0.5*reflection, -0.5*reflection*(1 - reflection**2))

    def collect(amplitude, chief, edge1, edge2):
        x = (chief.x - detector.x)*detector.nz - (chief.z - detector.z)*detector.nx
        slope = chief.dx*detector.nz - chief.dz*detector.nx
        low, high = sorted(
            (edge.x - detector.x)*detector.nz - (edge.z - detector.z)*detector.nx
            for edge in (edge1, edge2)
        )
        return Beam(amplitude, chief.optical_path - slope*x, slope, low, high)

    reference, front, back = (collect(amp, *triplet) for amp, triplet in zip(amplitudes, zip(*rays)))
    return reference, front, back


def intensity(beams: tuple[Beam, ...], x_mm: float, wavelength_um: float) -> float:
    """Intensity at one camera position, in relative units for one wavelength."""
    reference = beams[0]
    scale = math.tau * 1000 / wavelength_um
    field = sum(
        beam.amplitude * cmath.exp(1j * scale * (
            beam.path_at_center - reference.path_at_center + (beam.slope - reference.slope)*x_mm
        ))
        for beam in beams if beam.left <= x_mm <= beam.right
    )
    return abs(field)**2


def samples() -> dict[str, list[float]]:
    return {
        "angle": [0.005*i for i in range(-60, 61)],     # external angle, degrees
        "axial": [0.02*i for i in range(-65, 66)],      # sample Z shift, µm
        "thickness": [0.02*i for i in range(-65, 66)],  # thickness change, µm
    }


def _sample_fringe(state: ScanState, pixels: list[float]) -> tuple[dict, list[float]]:
    wave = state.wavelength_um
    ref, front, back = beams = camera_beams(state)
    profile = [intensity(beams, x, wave) for x in pixels]
    start = max(-CAMERA_HALF_X, *(beam.left for beam in beams))
    end = min(CAMERA_HALF_X, *(beam.right for beam in beams))
    shared = [sample for x, sample in zip(pixels, profile) if start < x < end]
    peak, trough = (max(shared), min(shared)) if shared else (0.0, 0.0)
    spatial_frequency = abs(front.slope - ref.slope) * 1000 / wave
    record = {
        "experiment": state.experiment,
        "wavelength_nm": wave*1000,
        "galvo_deg_mechanical": state.galvo_deg,
        "sample_external_angle_deg": state.external_angle_deg,
        "sample_shift_um": state.sample_shift_um,
        "sample_thickness_mm": state.sample_thickness_mm,
        "fringe_pitch_mm": 1/spatial_frequency if spatial_frequency else None,
        "front_opd_um_at_center": 1000*(front.path_at_center - ref.path_at_center),
        "back_opd_um_at_center": 1000*(back.path_at_center - ref.path_at_center),
        "beam_overlap_mm": max(0.0, end - start),
        "sampled_visibility_in_overlap": ((peak - trough)/(peak + trough) if peak + trough else None),
        "center_intensity_au": intensity(beams, 0.0, wave),
        "reference_opl_mm_at_center": ref.path_at_center,
        "front_opl_mm_at_center": front.path_at_center,
        "back_opl_mm_at_center": back.path_at_center,
    }
    return record, profile


def configuration_report(pixels: list[float]) -> list[dict]:
    """Predict beam overlap and OPD in the same order as the built OpticStudio model."""
    rows = []
    for number, state in enumerate(make_configurations(), start=1):
        record, _ = _sample_fringe(state, pixels)
        rows.append(dict(configuration=number, **record))
    return rows


def calculate_sweeps(pixels: list[float]):
    rows, images = [], {}
    for kind, values in samples().items():
        changes = {"angle": "galvo_deg", "axial": "sample_shift_um", "thickness": "thickness_change_um"}
        images[kind] = {wave: [] for wave in WAVELENGTHS_UM}
        for value in values:
            records = []
            for number, wave in enumerate(WAVELENGTHS_UM, start=1):
                state = ScanState(experiment=kind, wave_number=number,
                                  **{changes[kind]: value/2 if kind == "angle" else value})
                record, profile = _sample_fringe(state, pixels)
                images[kind][wave].append(profile)
                records.append(record)
            # A detector that integrates over both bands adds their intensities.
            combined = sum(row["center_intensity_au"] for row in records) / len(records)
            rows.extend(dict(row, equal_power_dual_band_center_intensity_au=combined) for row in records)
    return rows, images


def plot_sweeps(images, path: Path) -> None:
    import matplotlib.pyplot as plt

    labels = {
        "angle": ("Angle scan", "External sample angle (°)"),
        "axial": ("Sample Z scan", "Sample translation (µm)"),
        "thickness": ("Thickness scan", "Change in plate thickness (µm)"),
    }
    fig, axes = plt.subplots(len(WAVELENGTHS_UM), 4, figsize=(14, 6.3),
                             layout="constrained", squeeze=False)
    maximum = max(max(line) for scan in images.values() for image in scan.values() for line in image)
    for row, wave in enumerate(WAVELENGTHS_UM):
        ax = axes[row, 0]
        angle_map = images["angle"][wave]
        nominal = angle_map[len(angle_map)//2]
        dark = [0.0]*len(nominal)
        camera_rows = [
            nominal if abs(CAMERA_HALF_Y*(2*i/83 - 1)) <= BEAM_HALF_Y else dark
            for i in range(84)
        ]
        ax.imshow(camera_rows, origin="lower", aspect="equal", cmap="magma",
                  vmin=0, vmax=maximum, interpolation="nearest",
                  extent=(-CAMERA_HALF_X, CAMERA_HALF_X, -CAMERA_HALF_Y, CAMERA_HALF_Y))
        ax.set_title(f"Nominal camera · {wave*1000:.0f} nm", loc="left", fontsize=10)
        ax.set_ylabel("Camera Y (mm)", fontsize=9)
        ax.set_xlabel("Camera X (mm)", fontsize=9)
        ax.tick_params(labelsize=8)
    for column, (kind, values) in enumerate(samples().items(), start=1):
        title, ylabel = labels[kind]
        for row, wave in enumerate(WAVELENGTHS_UM):
            ax = axes[row, column]
            image = ax.imshow(images[kind][wave], origin="lower", aspect="auto",
                              cmap="magma", vmin=0, vmax=maximum, interpolation="nearest",
                              extent=(-CAMERA_HALF_X, CAMERA_HALF_X, values[0], values[-1]))
            ax.set_title(f"{title} · {wave*1000:.0f} nm", loc="left", fontsize=10)
            ax.set_ylabel(ylabel, fontsize=9)
            ax.set_xlabel("Camera X (mm)", fontsize=9)
            ax.tick_params(labelsize=8)
    fig.suptitle("Predicted Michelson camera fringes", fontsize=16, fontweight="bold")
    fig.colorbar(image, ax=axes, label="Relative irradiance", shrink=0.83)
    fig.savefig(path, dpi=160)
    plt.close(fig)


def export(output_dir: Path) -> int:
    """Save configuration predictions, dense sweeps and the optional figure."""
    count = 321
    pixels = [CAMERA_HALF_X*(2*i/(count - 1) - 1) for i in range(count)]
    rows, images = calculate_sweeps(pixels)
    sheet = output_dir / "fringe_sweeps.csv"
    write_rows(sheet, rows)
    print(f"Saved {sheet}")
    poses = output_dir / "interferometer_configurations.csv"
    write_rows(poses, configuration_report(pixels))
    print(f"Saved {poses}")
    figure = output_dir / "fringe_sweeps.png"
    try:
        plot_sweeps(images, figure)
    except ImportError:
        print("Install matplotlib to generate the fringe plots. The CSV is ready.")
    else:
        print(f"Saved {figure}")
    return 0
