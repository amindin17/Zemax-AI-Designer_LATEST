"""Load a versioned, declarative sequential design from JSON."""

from __future__ import annotations

import json
from pathlib import Path

from system_design import optics
from system_design.design import Design
from system_design.settings import _num
from system_design.surfaces import INF, stop


def _stop(name="stop", clear_radius=None):
    return optics.Optic(name, (stop(name=name, semi_diameter=clear_radius),))


PARTS = {
    "stop": _stop,
    "marker": optics.marker,
    "singlet": optics.singlet,
    "plano_convex": optics.plano_convex,
    "doublet": optics.doublet,
    "window": optics.window,
    "ideal_lens": optics.ideal_lens,
    "fold_mirror": optics.fold_mirror,
}
DESIGN_SETTINGS = {
    "title", "aperture_type", "aperture_value", "field_type", "fields",
    "wavelengths_um", "primary_wavelength", "image_name", "ray_check_at", "layout",
}
TEXT_PARAMETERS = {"name", "glass", "glass1", "glass2", "turn", "axis"}
RADIUS_PARAMETERS = {"r1", "r2", "r3"}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Repeated JSON key {key!r}.")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError(f"Use finite numbers in JSON, got {value}.")


def json_number(value, name):
    """Read a finite JSON number while rejecting booleans and strings."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a JSON number.")
    return _num(name, value)


def _part(spec, number: int) -> optics.Optic:
    if not isinstance(spec, dict):
        raise ValueError(f"Part {number} must be a JSON object.")
    params = dict(spec)
    kind = params.pop("type", None)
    if not isinstance(kind, str) or kind not in PARTS:
        raise ValueError(f"Part {number} has unknown type {kind!r}. Choose from {', '.join(PARTS)}.")
    try:
        gap = json_number(params.pop("air_after_mm", 0), "air_after_mm")
        for name, value in params.items():
            if name in TEXT_PARAMETERS:
                if not isinstance(value, str):
                    raise ValueError(f"{name} must be text.")
            elif name == "curved_side_first":
                if not isinstance(value, bool):
                    raise ValueError(f"{name} must be true or false.")
            elif value is None and name in RADIUS_PARAMETERS:
                params[name] = INF
            else:
                params[name] = json_number(value, name)
        return PARTS[kind](**params).with_gap(gap)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Part {number} ({kind}): {exc}") from exc


def read_json_object(path: Path, description: str) -> dict:
    """Read a declarative JSON file with unambiguous keys and finite numbers."""
    with path.open(encoding="utf-8-sig") as stream:
        spec = json.load(stream, object_pairs_hook=_object, parse_constant=_invalid_constant)
    if not isinstance(spec, dict):
        raise ValueError(f"{description} must be a JSON object.")
    return spec


def load_recipe(path: Path) -> Design:
    """Convert a JSON recipe to the same Design used by Python prescriptions."""
    spec = read_json_object(path, "A recipe")
    unknown = spec.keys() - (DESIGN_SETTINGS | {"version", "object_distance_mm", "parts"})
    if unknown:
        raise ValueError(f"Unknown recipe keys: {', '.join(sorted(unknown))}.")
    version = spec.get("version")
    if type(version) is not int or version != 1:
        raise ValueError("Set recipe version to 1.")
    parts = spec.get("parts")
    if not isinstance(parts, list) or not parts:
        raise ValueError("A recipe needs a non-empty parts list.")

    distance = spec.get("object_distance_mm")
    settings = {key: spec[key] for key in DESIGN_SETTINGS if key in spec}
    return Design(
        surfaces=[_part(part, index) for index, part in enumerate(parts, start=1)],
        object_distance=INF if distance is None else json_number(distance, "object_distance_mm"),
        save_as=f"output/{path.stem}.zmx",
        **settings,
    )
