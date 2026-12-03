"""Locate sequential ray clipping and export surface-local footprints."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from system_design.analysis import trace_normalized_rays
from system_design.configurations import preserve_configuration, read_mirror_pose, select_configuration
from system_design.geometry import aperture_outline, finite_number, lens_scale
from system_design.report import pupil_grid, spot_statistics, trace_cases, write_rows
from system_design.session import find_surface


def _footprint(metadata, pupil, local_rays, image_rays, surface, scale):
    rows = []
    for (px, py), local, image in zip(pupil, local_rays, image_rays, strict=True):
        x = y = None
        if local.error_code:
            status = "trace_failed"
        elif 0 < local.vignetted_at < surface:
            status = "clipped_before"
        elif local.vignetted_at not in (0, surface):
            status = "no_intercept"
        else:
            x, y = (finite_number(value, scale) for value in (local.x, local.y))
            if x is None or y is None:
                x = y = None
                status = "no_intercept"
            elif local.vignetted_at == surface or (image.error_code == 0 and image.vignetted_at == surface):
                status = "clipped_here"
            else:
                status = "reached"
        rows.append(dict(metadata, pupil_x=px, pupil_y=py, x_mm=x, y_mm=y, status=status,
                         error_code=local.error_code, vignetted_at=local.vignetted_at))
    return rows


def _plot_footprint(path: Path, aperture: dict, points: list[dict]) -> None:
    try:
        from matplotlib.figure import Figure
        from matplotlib.patches import Ellipse, Rectangle
    except ImportError as exc:
        raise RuntimeError("The CSVs are saved. Install matplotlib in this interpreter to use --plot.") from exc

    figure = Figure(figsize=(6.4, 5.2), layout="constrained")
    axes = figure.subplots()
    center = (aperture["center_x_mm"], aperture["center_y_mm"])
    half_x, half_y = aperture["half_width_x_mm"], aperture["half_width_y_mm"]
    shape = aperture["shape"]
    if shape and None not in (*center, half_x, half_y):
        style = dict(fill=False, edgecolor="#303540", linewidth=1.2, linestyle="--")
        label = aperture["outline_source"].capitalize()
        if shape == "rectangle":
            axes.add_patch(Rectangle((center[0] - half_x, center[1] - half_y),
                                     2 * half_x, 2 * half_y, label=label, **style))
        else:
            axes.add_patch(Ellipse(center, 2 * half_x, 2 * half_y, label=label, **style))
        inner = aperture["inner_radius_mm"]
        if inner is not None and inner > 0:
            axes.add_patch(Ellipse(center, 2 * inner, 2 * inner, **style))
    for status, label, color, marker in (
        ("reached", "Reached surface", "#2166ac", "o"),
        ("clipped_here", "Clipped here", "#b2182b", "x"),
    ):
        group = [(row["x_mm"], row["y_mm"]) for row in points
                 if row["status"] == status and row["x_mm"] is not None]
        if group:
            x, y = zip(*group)
            axes.scatter(x, y, color=color, label=label, s=16, marker=marker)
    axes.set(xlabel="Local X (mm)", ylabel="Local Y (mm)", aspect="equal")
    caption = f'Surface {aperture["surface"]} {aperture["comment"]}'.strip()
    pose = (f'Configuration {aperture["configuration"]}, field {aperture["field"]}, '
            f'{aperture["wavelength_um"]:g} µm')
    axes.set_title(f"{caption}\n{pose}", loc="left", fontsize=10, pad=9)
    axes.grid(alpha=0.2)
    if axes.get_legend_handles_labels()[0]:
        axes.legend(loc="best")
    axes.autoscale_view()
    figure.savefig(path, dpi=170)


def export_diagnostics(session, output: Path, *, surface=None, samples_across: int = 11,
                       configuration: int | None = None, all_configurations: bool = False,
                       field: int | None = None, wave: int | None = None,
                       mirror: str | None = None, plot: bool = False) -> int:
    """Count first vignette codes and trace footprints to the selected apertures."""
    if session.oss.Mode != "Sequential":
        raise ValueError("Clipping diagnostics require a sequential lens.")
    if configuration is not None and all_configurations:
        raise ValueError("Select one configuration or all configurations.")
    pupil = pupil_grid(samples_across)
    mce, lde = session.oss.MCE, session.lde
    active = int(mce.CurrentConfiguration)
    numbers = (range(1, int(mce.NumberOfConfigurations) + 1) if all_configurations
               else (active if configuration is None else configuration,))
    image = int(lde.NumberOfSurfaces) - 1
    selected = find_surface(lde, surface) if surface is not None else None
    cases, apertures, footprints = [], [], []
    worst = None
    with preserve_configuration(mce):
        for number in numbers:
            select_configuration(mce, number)
            scale = lens_scale(session.system_data)
            pose = {} if mirror is None else read_mirror_pose(session.oss, mirror)
            for case, field_coordinates in trace_cases(session, field, wave):
                metadata = dict(case, pupil_grid=samples_across, **pose)
                wavelength = case["wavelength"]
                image_rays = trace_normalized_rays(session, image, pupil, wavelength, field=field_coordinates)
                statistics = spot_statistics(image_rays, scale)
                clipped = Counter(ray.vignetted_at for ray in image_rays
                                  if ray.error_code == 0 and 1 <= ray.vignetted_at <= image)
                by_count = sorted(clipped, key=lambda index: (-clipped[index], index))
                statistics["first_vignetted_surface"] = min(clipped, default=None)
                cases.append(dict(metadata, **statistics, pupil_rays=len(pupil),
                                  most_clipped_surface=by_count[0] if by_count else None,
                                  unassigned_vignetted_rays=statistics["vignetted_rays"] - sum(clipped.values())))

                # A healthy case still has a useful footprint at the image plane.
                targets = sorted(set(clipped) | {selected}) if selected is not None else sorted(clipped) or [image]
                for index in targets:
                    row = lde.GetSurfaceAt(index)
                    at_surface = dict(metadata, surface=index, comment=str(row.Comment or ""))
                    local_rays = image_rays if index == image else trace_normalized_rays(
                        session, index, pupil, wavelength, field=field_coordinates)
                    points = _footprint(at_surface, pupil, local_rays, image_rays, index, scale)
                    clipping = dict(at_surface, **aperture_outline(row, scale),
                                    first_vignetted_rays=clipped[index],
                                    recorded_intercepts=sum(point["x_mm"] is not None for point in points))
                    apertures.append(clipping)
                    footprints.extend(points)
                    if worst is None or clipped[index] > worst[0]["first_vignetted_rays"]:
                        worst = clipping, points

    if not cases:
        raise RuntimeError("The lens returned no fields or wavelengths to trace.")
    for name, rows in (("ray_summary", cases), ("clipping_surfaces", apertures), ("footprints", footprints)):
        path = output / f"{name}.csv"
        write_rows(path, rows)
        print(f"Saved {path}")
    aperture, points = worst
    count = aperture["first_vignetted_rays"]
    if count:
        print(f'Largest first-vignette count: {count}/{len(pupil)} at surface {aperture["surface"]} '
              f'({aperture["comment"]}), configuration {aperture["configuration"]}, '
              f'field {aperture["field"]}, wavelength {aperture["wavelength"]}.')
    else:
        print("No first-vignette codes were assigned to a surface. See ray_summary.csv for trace failures.")
    if plot:
        path = output / "worst_footprint.png"
        _plot_footprint(path, aperture, points)
        print(f"Saved {path}")
    return 0
