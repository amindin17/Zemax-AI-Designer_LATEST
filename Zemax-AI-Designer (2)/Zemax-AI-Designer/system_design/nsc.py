"""Shared object definitions and writer for pure non-sequential designs."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Component:
    """One native NSC object in global or reference-object coordinates."""

    name: str
    kind: str
    position: tuple[float, float, float]
    parameters: dict[str, float | int]
    tilt_y: float = 0.0
    material: str = ""
    reference: str | None = None


def rectangle(name, position, half_width, half_height, tilt_y, material, *, reference=None):
    return Component(name, "Rectangle", position,
                     {"XHalfWidth": half_width, "YHalfWidth": half_height},
                     tilt_y, material, reference)


def write_components(editor, object_types, components) -> dict[str, int]:
    numbers: dict[str, int] = {}
    # A fresh NSC editor can already contain a Null Object in its first row.
    for number, component in enumerate(components, start=1):
        try:
            row = (editor.GetObjectAt(number) if number <= editor.NumberOfObjects
                   else editor.InsertNewObjectAt(number))
            object_type = getattr(object_types, component.kind)
            if not row.ChangeType(row.GetObjectTypeSettings(object_type)):
                raise RuntimeError(f"OpticStudio rejected the {component.kind} object type.")
            row.Comment = component.name
            if component.reference is not None:
                row.RefObject = numbers[component.reference]
            row.XPosition, row.YPosition, row.ZPosition = component.position
            row.TiltAboutY = component.tilt_y
            if component.material:
                row.Material = component.material
            if component.parameters:
                data = row.ObjectData
                for parameter, value in component.parameters.items():
                    setattr(data, parameter, value)
            numbers[component.name] = number
        except Exception as exc:
            raise RuntimeError(f"Object {number} ({component.name}): {exc}") from exc
    return numbers
