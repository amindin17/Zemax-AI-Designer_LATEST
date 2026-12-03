"""Stage an axial move of a component in a sequential lens."""

from __future__ import annotations

import math
from dataclasses import dataclass

from system_design.configurations import is_coordinate_break, preserve_configuration, select_configuration, travel_sign
from system_design.geometry import SurfaceFrame, surface_frame
from system_design.interrupt import INFINITE, _stage_edit
from system_design.session import find_surface
from system_design.settings import _num

POSITION_TOLERANCE_MM = 1e-7


@dataclass(frozen=True)
class _SurfaceGeometry:
    frame: SurfaceFrame
    thickness: float
    radius: float
    conic: float


def _geometry(lde, reference: int) -> dict[int, _SurfaceGeometry]:
    # Include the object only if it is the fixed reference for this move.
    geometry = {}
    for index in range(0 if reference == 0 else 1, int(lde.NumberOfSurfaces)):
        row = lde.GetSurfaceAt(index)
        frame = surface_frame(lde, index)
        if frame is None:
            raise ValueError(f"OpticStudio did not return a global frame for surface {index}.")
        geometry[index] = _SurfaceGeometry(frame, float(row.Thickness), float(row.Radius), float(row.Conic))
    return geometry


def _new_gaps(lde, first: int, last: int, offset: float, configuration: int) -> tuple[float, float]:
    direction = travel_sign(lde, first)
    updated = []
    for index, delta in ((first - 1, offset), (last, -offset)):
        row = lde.GetSurfaceAt(index)
        air = ("", "AIR", "MIRROR") if index == first - 1 else ("", "AIR")
        if str(row.Material).strip().upper() not in air:
            raise ValueError(f"Configuration {configuration}: surface {index} must be followed by air.")
        if str(row.ThicknessCell.Solve) not in ("Fixed", "Variable", "None", "None_"):
            raise ValueError(f"Configuration {configuration}: surface {index} thickness is controlled by a solve.")
        gap = direction * float(row.Thickness)
        if not 0 <= gap < INFINITE:
            raise ValueError(f"Configuration {configuration}: surface {index} needs a finite, forward air gap.")
        if gap + delta < -POSITION_TOLERANCE_MM:
            raise ValueError(f"Configuration {configuration}: the move exceeds the {gap:g} mm gap at surface {index}.")
        updated.append(direction * max(0.0, gap + delta))
    return updated[0], updated[1]


def _verify(lde, before, first, last, delta, new_gaps, configuration) -> None:
    reference = first - 1
    after = _geometry(lde, reference)
    a, b = before[reference].frame.origin, after[reference].frame.origin
    shift = tuple(new - old for old, new in zip(a, b))
    changed_thickness = {reference: new_gaps[0], last: new_gaps[1]}
    for index, old in before.items():
        new = after[index]
        actual = tuple(to - start - origin_shift
                       for start, to, origin_shift in zip(old.frame.origin, new.frame.origin, shift))
        expected = delta if first <= index <= last else (0.0, 0.0, 0.0)
        if (math.dist(actual, expected) > POSITION_TOLERANCE_MM
                or math.dist(old.frame.rotation, new.frame.rotation) > 1e-9
                or not math.isclose(new.thickness, changed_thickness.get(index, old.thickness),
                                    rel_tol=0.0, abs_tol=POSITION_TOLERANCE_MM)
                or not math.isclose(new.radius, old.radius, rel_tol=1e-12, abs_tol=1e-9)
                or not math.isclose(new.conic, old.conic, rel_tol=1e-12, abs_tol=1e-9)):
            raise ValueError(f"Configuration {configuration}: the move also changes the geometry at surface {index}. "
                             "Check the axial frames and dependent solves.")


def _translate(staged, first, last, offset_mm) -> None:
    offset = _num("Axial offset (mm)", offset_mm, nonzero=True)
    lde, mce = staged.LDE, staged.MCE
    first, last = find_surface(lde, first), find_surface(lde, last)
    if first > last or last == int(lde.NumberOfSurfaces) - 1:
        raise ValueError("Select a surface range in light-path order, ending before the image.")
    for i in range(1, int(mce.NumberOfOperands) + 1):
        operand = mce.GetOperandAt(i)
        if str(operand.Type) == "THIC" and int(operand.Param1) in (first - 1, last):
            raise ValueError(f"Surface {operand.Param1} thickness is controlled by a THIC configuration operand.")

    cases = {}
    with preserve_configuration(mce):
        for number in range(1, int(mce.NumberOfConfigurations) + 1):
            select_configuration(mce, number)
            for i in range(first, last + 1):
                row = lde.GetSurfaceAt(i)
                if (is_coordinate_break(row) or str(row.Material).strip().upper() == "MIRROR"
                        or bool(getattr(getattr(row, "TypeData", None), "IgnoreSurface", False))):
                    raise ValueError(f"Configuration {number}: select an active, straight group of surfaces. "
                                     f"Check surface {i}.")
            gaps = _new_gaps(lde, first, last, offset, number)
            before = _geometry(lde, first - 1)
            delta = tuple(travel_sign(lde, first) * offset * axis for axis in before[first].frame.axis)
            cases[number] = gaps, before, delta

    active = int(mce.CurrentConfiguration)
    gaps, before, _ = cases[active]
    if any(expected_gaps != gaps for expected_gaps, _, _ in cases.values()):
        raise ValueError("The bounding gaps require different thicknesses across configurations.")
    lde.GetSurfaceAt(first - 1).Thickness, lde.GetSurfaceAt(last).Thickness = gaps
    with preserve_configuration(mce):
        for number, (expected_gaps, geometry, delta) in cases.items():
            select_configuration(mce, number)
            staged.update_status()
            _verify(lde, geometry, first, last, delta, expected_gaps, number)
    print(f"Staged axial move of surfaces {first} through {last}: {offset:+g} mm along the beam.")
    for index, new in zip((first - 1, last), gaps):
        print(f"  Surface {index} thickness: {before[index].thickness:g} to {new:g} mm")
    print(f"  Verified the downstream vertices and orientations in {len(cases)} configuration(s).")


def move_axial(first, last, offset_mm: float, *, ask_first: bool = True, save_as=None,
               preview_only: bool = False, debug: bool = False) -> int:
    """Translate an air-spaced group along local Z and preserve the rest of the layout."""
    return _stage_edit(lambda staged: _translate(staged, first, last, offset_mm), ask_first=ask_first,
                       save_as=save_as, preview_only=preview_only, base_configuration=None, debug=debug)
