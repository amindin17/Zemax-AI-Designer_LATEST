"""Native OpticStudio configuration controls for sequential mirror poses."""

from __future__ import annotations

import math
from contextlib import contextmanager
from dataclasses import dataclass

from system_design.geometry import surface_frame
from system_design.optics import MirrorPose
from system_design.session import find_surface

TILT_PARAMETERS = {"x": 3, "y": 4}
CELL_VALUES = {"Double": "DoubleValue", "Integer": "IntegerValue", "String": "Value"}


def select_configuration(mce, number: int) -> None:
    count = int(mce.NumberOfConfigurations)
    if type(number) is not int or not 1 <= number <= count:
        raise ValueError(f"Select a configuration from 1 to {count}.")
    if mce.CurrentConfiguration != number:
        mce.SetCurrentConfiguration(number)
        if mce.CurrentConfiguration != number:
            raise RuntimeError(f"OpticStudio could not select configuration {number}.")


@contextmanager
def preserve_configuration(mce):
    original = int(mce.CurrentConfiguration)
    try:
        yield
    finally:
        select_configuration(mce, original)


def is_coordinate_break(row) -> bool:
    return "coordinate" in str(row.TypeName).lower()


def require_shared_thickness(mce, *surfaces: int) -> None:
    """Check that selected thicknesses are shared by all configurations."""
    for index in range(1, int(mce.NumberOfOperands) + 1):
        operand = mce.GetOperandAt(index)
        if str(operand.Type) == "THIC" and int(operand.Param1) in surfaces:
            raise ValueError(f"Surface {operand.Param1} thickness is controlled by a THIC configuration operand.")


def editable_thickness(row, surface: int, configuration: int) -> float:
    """Read a thickness that accepts a direct change to its value."""
    if str(row.ThicknessCell.Solve) not in ("Fixed", "Variable", "None", "None_"):
        raise ValueError(f"Configuration {configuration}: surface {surface} thickness is controlled by a solve.")
    return float(row.Thickness)


def _is_ignored(row) -> bool:
    return bool(getattr(getattr(row, "TypeData", None), "IgnoreSurface", False))


def travel_sign(lde, index: int) -> int:
    """Return the direction along local Z before the selected surface."""
    mirrors = (lde.GetSurfaceAt(i) for i in range(1, index))
    reflections = sum(str(row.Material).strip().upper() == "MIRROR"
                      and not _is_ignored(row) for row in mirrors)
    return -1 if reflections % 2 else 1


@dataclass(frozen=True)
class ConfiguredMirror:
    name: str
    entry: int
    direction: int
    nominal: MirrorPose
    poses: tuple[MirrorPose, ...]

    @property
    def parameter(self) -> int:
        return TILT_PARAMETERS[self.nominal.axis]

    def tilts(self, pose: MirrorPose) -> tuple[float, float]:
        first, last = pose.tilts()
        return self.direction * first, self.direction * last


def _base_settings(mce, base: int) -> list[tuple]:
    """Read the effective settings of existing operands from the chosen column."""
    settings = []
    for index in range(1, int(mce.NumberOfOperands) + 1):
        row = mce.GetOperandAt(index)
        if str(row.Type) == "MOFF":
            continue
        original = row.GetOperandCell(base)
        attribute = CELL_VALUES[str(original.DataType)]
        settings.append((row, attribute, getattr(original, attribute)))
    return settings


def _link_exit(lde, mirror: ConfiguredMirror, column, constants) -> None:
    """Make the exit tilt a live pickup from the entry tilt in the same pose."""
    cell = lde.GetSurfaceAt(mirror.entry + 2).GetSurfaceCell(column)
    data = cell.CreateSolveType(constants.SolveType.SurfacePickup)
    pickup = data._S_SurfacePickup
    pickup.Surface = mirror.entry
    pickup.Column = column
    if mirror.nominal.scan_deg is None:
        pickup.ScaleFactor, pickup.Offset = 1.0, 0.0
    else:
        pickup.ScaleFactor = -1.0
        pickup.Offset = 2.0 * mirror.nominal.fold_deg * mirror.direction
    if cell.SetSolveData(data) != constants.SolveStatus.Success:
        raise RuntimeError(f"OpticStudio could not link the exit tilt for {mirror.name}.")


def _position(lde, surface: int) -> str | None:
    try:
        frame = surface_frame(lde, surface)
    except Exception:
        return None
    if frame is None:
        return None
    return "(" + ", ".join(f"{v:+.3f}" for v in frame.origin) + ") mm"


def configure_mirrors(system, mirrors: list[ConfiguredMirror], base: int, constants) -> None:
    """Append one configuration per requested motion and verify the actual editor values."""
    lde, mce = system.LDE, system.MCE
    select_configuration(mce, base)
    base_settings = _base_settings(mce, base)
    additions = {}
    for index, mirror in enumerate(mirrors):
        for pose in mirror.poses:
            if pose == mirror.nominal:
                continue
            number = int(mce.NumberOfConfigurations) + 1
            if not mce.AddConfiguration(False) or int(mce.NumberOfConfigurations) != number:
                raise RuntimeError(f"OpticStudio could not append configuration {number}.")
            for operand, attribute, value in base_settings:
                setattr(operand.GetOperandCell(number), attribute, value)
            additions[number] = (index, pose)

    last = int(mce.NumberOfConfigurations)
    pram = constants.MCE.MultiConfigOperandType.PRAM
    controls = {(mirror.entry, mirror.parameter) for mirror in mirrors}
    for operand, _, _ in base_settings:
        if operand.Type == pram:
            target = (int(operand.Param1), int(operand.Param2))
            if target in controls or (target[0] - 2, target[1]) in controls:
                raise ValueError(f"An existing PRAM operand already controls surface {target[0]}.")

    columns = []
    expected = []
    for index, mirror in enumerate(mirrors):
        column = getattr(constants.LDE.SurfaceColumn, f"Par{mirror.parameter}")
        columns.append(column)
        row = mce.AddOperand()
        if row is None or not row.ChangeType(pram):
            raise RuntimeError(f"OpticStudio could not add the entry tilt operand for {mirror.name}.")
        row.Param1, row.Param2 = mirror.entry, mirror.parameter
        values = []
        for number in range(1, last + 1):
            changed, pose = additions.get(number, (-1, mirror.nominal))
            tilts = mirror.tilts(pose if changed == index else mirror.nominal)
            row.GetOperandCell(number).DoubleValue = tilts[0]
            values.append(tilts)
        expected.append(values)
        _link_exit(lde, mirror, column, constants)

    print(f"\nMirror configurations (base configuration {base}):")
    with preserve_configuration(mce):
        for number in range(1, last + 1):
            select_configuration(mce, number)
            if number in additions:
                for operand, attribute, value in base_settings:
                    cell = operand.GetOperandCell(number)
                    if getattr(cell, attribute) != value:
                        raise RuntimeError(f"Configuration {number} could not inherit operand "
                                           f"{operand.OperandNumber} from configuration {base}.")
            for mirror, column, values in zip(mirrors, columns, expected):
                if (number == base or number in additions) and any(
                    _is_ignored(lde.GetSurfaceAt(i)) for i in range(mirror.entry, mirror.entry + 3)
                ):
                    raise ValueError(f"Configuration {number} ignores a surface of {mirror.name}.")
                found = tuple(float(lde.GetSurfaceAt(i).GetSurfaceCell(column).DoubleValue)
                              for i in (mirror.entry, mirror.entry + 2))
                if not all(math.isclose(a, b, rel_tol=0.0, abs_tol=1e-7)
                           for a, b in zip(found, values[number - 1])):
                    raise RuntimeError(f"Configuration {number}, {mirror.name}: expected break tilts "
                                       f"{values[number - 1]}, got {found}.")
            if number in additions:
                index, pose = additions[number]
                mirror = mirrors[index]
                kind = "scan offset" if pose.scan_deg is not None else "fold tilt"
                change = 2.0 * (pose.command_deg - mirror.nominal.command_deg)
                print(f"  {number}: {mirror.name}, {kind} {pose.command_deg:+g}° mechanical, "
                      f"beam change {change:+g}° from base")
                following = mirror.entry + 3
                if pose.scan_deg is None and following < int(lde.NumberOfSurfaces) - 1:
                    position = _position(lde, following)
                    if position is not None:
                        comment = str(lde.GetSurfaceAt(following).Comment)
                        print(f"     Following surface {following} ({comment}) in global XYZ: {position}")
            elif number == base:
                print(f"  {number}: base pose")
            else:
                continue
            end = int(lde.NumberOfSurfaces) - 1
            position = _position(lde, end)
            if position is not None:
                print(f"     Image vertex in global XYZ: {position}")
    select_configuration(mce, base)


def read_mirror_pose(system, target: str) -> dict:
    """Read the real coordinate-break angles of a configured mirror."""
    import zospy as zp

    lde, mce = system.LDE, system.MCE
    index = find_surface(lde, target)
    row = lde.GetSurfaceAt(index)
    if not (2 <= index <= int(lde.NumberOfSurfaces) - 2 and str(row.Material).upper() == "MIRROR"
            and is_coordinate_break(lde.GetSurfaceAt(index - 1))
            and is_coordinate_break(lde.GetSurfaceAt(index + 1))):
        raise ValueError(f"{target!r} must be a mirror between two coordinate breaks.")
    pram = zp.constants.Editors.MCE.MultiConfigOperandType.PRAM
    operands = (mce.GetOperandAt(i) for i in range(1, int(mce.NumberOfOperands) + 1))
    parameters = {int(o.Param2) for o in operands
                  if o.Type == pram and o.Param1 == index - 1 and o.Param2 in TILT_PARAMETERS.values()}
    if len(parameters) != 1:
        raise ValueError(f"{target!r} needs one configured X or Y entry tilt.")
    parameter = parameters.pop()
    column = getattr(zp.constants.Editors.LDE.SurfaceColumn, f"Par{parameter}")
    direction = travel_sign(lde, index)
    first, last = (direction * float(lde.GetSurfaceAt(i).GetSurfaceCell(column).DoubleValue)
                   for i in (index - 1, index + 1))
    return {
        "mirror": str(row.Comment),
        "mirror_axis": "x" if parameter == 3 else "y",
        "mirror_tilt_deg": first,
        "fold_tilt_deg": (first + last) / 2.0,
        "mechanical_scan_deg": (first - last) / 2.0,
        "optical_scan_deg": first - last,
    }
