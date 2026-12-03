"""The design data model and offline validation."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Sequence

from system_design.optics import Optic
from system_design.settings import (
    APERTURE_ALIASES,
    INFINITE_OBJECT_DISTANCE,
    _items,
    _num,
    _text,
    normalize_aperture,
    normalize_fields,
    normalize_wavelengths,
)
from system_design.surfaces import INF, Surface

PROJECT_ROOT = Path(__file__).resolve().parents[1]
LAYOUTS = ("2d", "3d", "shaded")


@dataclass
class Design:
    """A sequential optical prescription. Distances are in mm and angles in degrees."""

    surfaces: Sequence
    title: str = "My design"
    aperture_type: str = "entrance_pupil_diameter"
    aperture_value: float | None = 10.0
    field_type: str = "angle"
    fields: Sequence = (0.0,)
    wavelengths_um: Sequence = (0.5876,)
    primary_wavelength: int = 1
    object_distance: float = INF
    image_name: str = "image"
    ray_check_at: Sequence | str | int | None = ("image",)
    layout: str | None = "3d"
    save_as: str | Path | None = None

    def __post_init__(self):
        key = str(self.aperture_type).strip().lower()
        self.aperture_type = APERTURE_ALIASES.get(key, key)
        if self.layout is not None:
            self.layout = str(self.layout).strip().lower()
            if self.layout not in LAYOUTS:
                raise ValueError(f"layout must be one of {LAYOUTS} or None, got {self.layout!r}")
        self.object_distance = _num("object_distance", self.object_distance,
                                    positive=True, allow_inf=True)
        self.image_name = _text("image_name", self.image_name) or "image"
        if isinstance(self.ray_check_at, (str, int)):
            self.ray_check_at = [self.ray_check_at]


@dataclass(frozen=True)
class Prescription:
    """Surface order and names as they will appear in the Lens Data Editor."""

    rows: tuple[Surface, ...]
    stop_index: int
    object_distance: float
    image_name: str
    names: dict[str, int]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class CheckedDesign:
    """Values prepared by validate() for a build or an offline preview."""

    title: str
    prescription: Prescription
    aperture: tuple[str, float | None]
    field_type: str
    fields: tuple[tuple[float, float, float], ...]
    wavelengths: tuple[tuple[float, float], ...]
    primary_wavelength: int
    ray_planes: dict[str, int]
    layout: str | None
    save_path: Path | None


def _flatten(items, label: str = "surfaces"):
    for index, item in enumerate(_items(label, items), start=1):
        if isinstance(item, (Surface, Optic)):
            yield item
        elif isinstance(item, (list, tuple)):
            yield from _flatten(item, f"{label} entry {index}")
        else:
            raise ValueError(f"{label} entry {index} must be a surface or optic, got {item!r}. "
                             "Use helpers such as surface(), stop() or lens().")


def _prescription_rows(items):
    direction = 1
    for item in _flatten(items):
        rows = item.prescription_rows(direction) if isinstance(item, Optic) else (item,)
        for row in rows:
            yield row
            if row.material.strip().upper() == "MIRROR":
                direction = -direction


def prepare_prescription(design: Design) -> Prescription:
    rows = tuple(_prescription_rows(design.surfaces))
    if not rows:
        raise ValueError("surfaces is empty. Add at least one surface, e.g. stop().")

    explicit_stops = [i for i, row in enumerate(rows, start=1) if row.is_stop]
    if len(explicit_stops) > 1:
        raise ValueError(f"Only one stop() is allowed. Found stops at surfaces {explicit_stops}.")

    if explicit_stops:
        stop_index = explicit_stops[0]
        if rows[stop_index - 1].kind == "coordinate_break":
            raise ValueError("The stop cannot be a coordinate break.")
        notes = ()
    else:
        stop_index = next((i for i, row in enumerate(rows, start=1)
                           if row.kind != "coordinate_break"), None)
        if stop_index is None:
            raise ValueError("The design needs at least one non-coordinate-break surface for the stop.")
        notes = (f"No stop() given. Using surface {stop_index} as the stop.",)

    names: dict[str, int] = {}
    named_rows = []
    for index, row in enumerate(rows, start=1):
        base = row.name or f"S{index}"
        name, suffix = base, 2
        while name in names or name == design.image_name:
            name, suffix = f"{base} #{suffix}", suffix + 1
        names[name] = index
        named_rows.append(row if name == row.name else replace(row, name=name))

    names[design.image_name] = len(rows) + 1
    return Prescription(tuple(named_rows), stop_index, design.object_distance,
                        design.image_name, names, notes)


def _ray_planes(targets, names: dict[str, int]) -> dict[str, int]:
    if targets is None:
        return {}
    planes = {}
    for target in _items("ray_check_at", targets):
        if isinstance(target, int) and not isinstance(target, bool):
            if not 1 <= target <= len(names):
                raise ValueError(f"ray_check_at: surface number must be from 1 to {len(names)}, got {target}.")
            label, index = f"S{target}", target
        elif isinstance(target, str) and target in names:
            label, index = target, names[target]
        else:
            raise ValueError(f"ray_check_at: no surface named {target!r}. "
                             f"Available names: {', '.join(repr(name) for name in names)}.")
        if label in planes and planes[label] != index:
            raise ValueError(f"ray_check_at: {label!r} refers to two surfaces. Use unique names or numbers.")
        planes[label] = index
    return planes


def resolve_save_path(value: str | Path | None) -> Path | None:
    """Resolve a lens path relative to the project and validate its extension."""
    if value is None or value == "":
        return None
    if not isinstance(value, (str, Path)):
        raise ValueError("save_as must be a filename or None.")
    path = Path(value).expanduser()
    if path.suffix.lower() not in (".zmx", ".zos"):
        raise ValueError(f"save_as must end in .zmx or .zos, got {value!r}.")
    path = (PROJECT_ROOT / path).resolve()
    if path.is_dir():
        raise ValueError(f"save_as points to a directory: {path}")
    for parent in path.parents:
        if parent.exists() and not parent.is_dir():
            raise ValueError(f"save_as has a parent that is not a directory: {parent}")
    return path


def validate(design: Design) -> CheckedDesign:
    """Check the prescription without connecting or writing any files."""
    if not isinstance(design, Design):
        raise ValueError("Expected a Design(...) object.")
    design = replace(design)  # Recheck settings that callers may have edited since construction.
    prescription = prepare_prescription(design)
    aperture = normalize_aperture(design.aperture_type, design.aperture_value)
    field_type, fields = normalize_fields(
        design.fields,
        design.field_type,
        object_at_infinity=design.object_distance >= INFINITE_OBJECT_DISTANCE,
    )
    wavelengths, primary = normalize_wavelengths(design.wavelengths_um, design.primary_wavelength)
    return CheckedDesign(
        title=_text("title", design.title),
        prescription=prescription,
        aperture=aperture,
        field_type=field_type,
        fields=tuple(fields),
        wavelengths=tuple(wavelengths),
        primary_wavelength=primary,
        ray_planes=_ray_planes(design.ray_check_at, prescription.names),
        layout=design.layout,
        save_path=resolve_save_path(design.save_as),
    )
