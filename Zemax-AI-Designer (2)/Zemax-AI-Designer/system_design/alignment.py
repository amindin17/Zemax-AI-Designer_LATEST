"""Place tilt and decentre coordinate breaks around a sequential lens group."""

from __future__ import annotations

import math
from dataclasses import dataclass

from system_design.configurations import (
    editable_thickness,
    is_coordinate_break,
    preserve_configuration,
    require_shared_thickness,
    select_configuration,
    travel_sign,
)
from system_design.geometry import same_frame, surface_geometry
from system_design.interrupt import INFINITE, _stage_edit
from system_design.session import find_surface
from system_design.settings import _num


@dataclass(frozen=True)
class Alignment:
    """Local decentre in mm and tilt in degrees, pivoting at the front by default."""

    dx_mm: float = 0.0
    dy_mm: float = 0.0
    tilt_x_deg: float = 0.0
    tilt_y_deg: float = 0.0
    tilt_z_deg: float = 0.0
    pivot_z_mm: float = 0.0

    def __post_init__(self):
        for name in ("dx_mm", "dy_mm", "tilt_x_deg", "tilt_y_deg", "tilt_z_deg", "pivot_z_mm"):
            object.__setattr__(self, name, _num(name, getattr(self, name)))
        if not any((self.dx_mm, self.dy_mm, self.tilt_x_deg, self.tilt_y_deg, self.tilt_z_deg)):
            raise ValueError("Specify at least one nonzero decentre or tilt.")


def _check_group(lde, first, last, configuration) -> None:
    direction = travel_sign(lde, first)
    for index in (first - 1, last):
        row = lde.GetSurfaceAt(index)
        media = ("", "AIR", "MIRROR") if index == first - 1 else ("", "AIR")
        if str(row.Material or "").strip().upper() not in media:
            raise ValueError(f"Configuration {configuration}: surface {index} must be followed by air.")
        gap = editable_thickness(row, index, configuration) * direction
        if math.isnan(gap) or gap < 0 or (index != 0 and gap >= INFINITE):
            raise ValueError(f"Configuration {configuration}: check the forward air gap at surface {index}.")
    for index in range(first, last + 1):
        row = lde.GetSurfaceAt(index)
        if (is_coordinate_break(row) or str(row.Material or "").strip().upper() == "MIRROR"
                or bool(row.TypeData.IgnoreSurface)):
            raise ValueError(f"Configuration {configuration}: select an active, straight lens group. Check surface {index}.")


def _insert_breaks(lde, first, last, alignment: Alignment) -> None:
    import zospy as zp

    settings = lde.GetTool_TiltDecenterElements()
    if settings is None:
        raise RuntimeError("OpticStudio did not open the Tilt/Decenter Elements tool.")
    settings.FirstSurface, settings.LastSurface = first, last
    settings.GlobalCoordinates = False
    settings.PivotX, settings.PivotY, settings.PivotZ = 0.0, 0.0, alignment.pivot_z_mm
    settings.DecenterX, settings.DecenterY = alignment.dx_mm, alignment.dy_mm
    settings.TiltX, settings.TiltY, settings.TiltZ = alignment.tilt_x_deg, alignment.tilt_y_deg, alignment.tilt_z_deg
    settings.Order = zp.constants.Editors.LDE.TiltDecenterOrderType.Decenter_Tilt
    settings.CoordinateBreakComment = "Group alignment"
    settings.PivotComment = "Alignment pivot"
    settings.HideTrailingDummySurface = True
    error = lde.RunTool_TiltDecenterElements(settings)
    if error is not None:
        raise RuntimeError(f"OpticStudio could not tilt/decentre the group: {getattr(error, 'Message', error)}")


def _verify(lde, original, indices, first, last, reference, configuration) -> None:
    changed = {index: surface_geometry(lde, after) for index, after in indices.items() if index in original}
    for index, old in original.items():
        new = changed[index]
        anchor = first if first <= index <= last else reference
        if not same_frame(old.frame.relative_to(original[anchor].frame),
                          new.frame.relative_to(changed[anchor].frame)):
            raise RuntimeError(f"Configuration {configuration}: unplanned position or orientation change at surface {index}.")
        if (not math.isclose(old.radius, new.radius, rel_tol=1e-12, abs_tol=1e-9)
                or not math.isclose(old.conic, new.conic, rel_tol=1e-12, abs_tol=1e-9)
                or (index not in (first - 1, last)
                    and not math.isclose(old.thickness, new.thickness, rel_tol=0.0, abs_tol=1e-7))):
            raise RuntimeError(f"Configuration {configuration}: the shape or spacing changed at surface {index}.")
    before_pose = original[first].frame.relative_to(original[reference].frame)
    after_pose = changed[first].frame.relative_to(changed[reference].frame)
    if same_frame(before_pose, after_pose):
        raise RuntimeError(f"Configuration {configuration}: no motion was resolved for the selected group.")


def stage_alignment(session, first, last, alignment: Alignment) -> None:
    """Apply and verify a local rigid transform in a staged sequential system."""
    lde, mce = session.lde, session.oss.MCE
    first, last = find_surface(lde, first), find_surface(lde, last)
    count = int(lde.NumberOfSurfaces)
    if first > last or last == count - 1:
        raise ValueError("Select a surface range in light-path order, ending before the image.")
    require_shared_thickness(mce, first - 1, last)
    reference = first - 1 if first > 1 else last + 1
    ids = {index: int(lde.GetId(index)) for index in range(1, count)}
    original = {}
    with preserve_configuration(mce):
        for number in range(1, int(mce.NumberOfConfigurations) + 1):
            select_configuration(mce, number)
            _check_group(lde, first, last, number)
            # A finite object can serve as a fixed upstream datum.
            start = 0 if first == 1 and abs(float(lde.GetSurfaceAt(0).Thickness)) < INFINITE else 1
            original[number] = {index: surface_geometry(lde, index) for index in range(start, count)}
    if any(0 in geometry for geometry in original.values()):
        ids[0] = int(lde.GetId(0))

    _insert_breaks(lde, first, last, alignment)
    if int(mce.NumberOfConfigurations) != len(original):
        raise RuntimeError("OpticStudio changed the number of configurations during the alignment edit.")
    new_count = int(lde.NumberOfSurfaces)
    find_id = {int(lde.GetId(index)): index for index in range(new_count)}
    if (new_count <= count or len(find_id) != new_count or len(set(ids.values())) != len(ids)
            or any(key not in find_id for key in ids.values())):
        raise RuntimeError("OpticStudio did not preserve the existing surface IDs during the alignment edit.")
    indices = {old: find_id[key] for old, key in ids.items()}
    with preserve_configuration(mce):
        for number, geometry in original.items():
            select_configuration(mce, number)
            session.oss.update_status()
            _verify(lde, geometry, indices, first, last, reference, number)
    print(f"Aligned surfaces {indices[first]} through {indices[last]} about local Z = {alignment.pivot_z_mm:g} mm.")
    print(f"Checked the rigid group and surrounding optics in {len(original)} configuration(s).")


def align_group(first, last, alignment: Alignment, *, ask_first: bool = True, save_as=None,
                preview_only: bool = False, debug: bool = False) -> int:
    """Preview a lens-group alignment and optionally save the resulting copy."""
    return _stage_edit(lambda view: stage_alignment(view, first, last, alignment), ask_first=ask_first,
                       save_as=save_as, preview_only=preview_only, base_configuration=None, debug=debug)
