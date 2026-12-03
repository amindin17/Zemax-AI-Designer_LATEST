"""Validate system inputs and transfer checked settings to and from OpticStudio."""

from __future__ import annotations

import math
from numbers import Real
from typing import TYPE_CHECKING, Sequence

if TYPE_CHECKING:
    from system_design.design import CheckedDesign
    from system_design.session import ZemaxSession

INFINITE_OBJECT_DISTANCE = 1e10  # OpticStudio uses 1e10 for infinity.

APERTURE_ALIASES = {
    "epd": "entrance_pupil_diameter",
    "f_number": "image_space_fnum",
    "fnum": "image_space_fnum",
    "na": "object_space_na",
}


# Friendly names (used in your scripts) -> ZOS-API enum member names
APERTURE_TYPES = {
    "entrance_pupil_diameter": "EntrancePupilDiameter",
    "image_space_fnum": "ImageSpaceFNum",
    "object_space_na": "ObjectSpaceNA",
    "float_by_stop_size": "FloatByStopSize",
    "paraxial_working_fnum": "ParaxialWorkingFNum",
    "object_cone_angle": "ObjectConeAngle",
}

FIELD_TYPES = {
    "angle": "Angle",                                # degrees
    "object_height": "ObjectHeight",                 # lens units (finite object only)
    "paraxial_image_height": "ParaxialImageHeight",  # lens units
    "real_image_height": "RealImageHeight",          # lens units
    "theodolite_angle": "TheodoliteAngle",           # degrees
}


# ---- helpers ----------------------------------------------------------------
def _lookup(table: dict, key: str, what: str) -> str:
    normalized = str(key).strip().lower()
    if normalized not in table:
        raise ValueError(f"Unknown {what} {key!r}. Choose one of: {', '.join(table)}")
    return table[normalized]


def _num(what: str, value, *, positive: bool = False, nonzero: bool = False,
         allow_inf: bool = False) -> float:
    try:
        if isinstance(value, bool):
            raise TypeError
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{what} must be a number, got {value!r}") from None
    if math.isnan(v):
        raise ValueError(f"{what} must be a number, got NaN")
    if math.isinf(v) and not allow_inf:
        raise ValueError(f"{what} must be a finite number, got {v}")
    if positive and v <= 0:
        raise ValueError(f"{what} must be greater than 0, got {v}")
    if nonzero and v == 0:
        hint = " (use INF for a flat surface)" if "radius" in what else ""
        raise ValueError(f"{what} must not be 0{hint}")
    return v


def _text(what: str, value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{what} must be text in quotes, e.g. \"N-BK7\", got {value!r}")
    return value.strip()


def _items(what: str, value) -> tuple:
    if isinstance(value, (str, bytes, dict, set, frozenset)):
        raise ValueError(f"{what} must be an ordered sequence, got {value!r}")
    try:
        return tuple(value)
    except TypeError:
        raise ValueError(f"{what} must be an ordered sequence, got {value!r}") from None


def _check_weights(name: str, weights: list[float]) -> None:
    if any(w < 0 for w in weights):
        raise ValueError(f"{name} weights must be >= 0, got {weights}")
    if not any(w > 0 for w in weights):
        raise ValueError(f"At least one {name} weight must be > 0, got {weights}")


def normalize_aperture(aperture_type: str, value: float | None) -> tuple[str, float | None]:
    key = str(aperture_type).strip().lower()
    member = _lookup(APERTURE_TYPES, APERTURE_ALIASES.get(key, key), "aperture type")
    if member != "FloatByStopSize":
        if value is None:
            raise ValueError(f"An aperture value is required for {aperture_type!r}")
        value = _num("aperture value", value, positive=True)
    else:
        value = None

    return member, value


def _normalize_fields(fields: Sequence) -> list[tuple[float, float, float]]:
    """Accept y, (x, y) or (x, y, weight) for each field. Returns (x, y, weight) tuples."""
    rows = []
    for i, field in enumerate(_items("fields", fields), start=1):
        if isinstance(field, Real) and not isinstance(field, bool):
            x, y, w = 0.0, field, 1.0  # shorthand: a single number is a y-field
        else:
            values = _items(f"field {i}", field)
            if len(values) == 2:
                (x, y), w = values, 1.0
            elif len(values) == 3:
                x, y, w = values
            else:
                raise ValueError(f"Field {i} must be y, (x, y) or (x, y, weight), got {field!r}")
        rows.append((_num(f"field {i} x", x), _num(f"field {i} y", y),
                     _num(f"field {i} weight", w)))

    if not rows:
        raise ValueError("At least one field is required")
    _check_weights("field", [w for _, _, w in rows])
    return rows


def normalize_fields(
    fields: Sequence, field_type: str, *, object_at_infinity: bool,
) -> tuple[str, list[tuple[float, float, float]]]:
    rows = _normalize_fields(fields)
    member = _lookup(FIELD_TYPES, field_type, "field type")

    if member in ("Angle", "TheodoliteAngle"):
        for i, (x, y, _) in enumerate(rows, start=1):
            if abs(x) >= 90 or abs(y) >= 90:
                raise ValueError(f"Field {i}: angles must be between -90 and 90 degrees")
    if member == "ObjectHeight" and object_at_infinity:
        raise ValueError("'object_height' needs a finite object distance; "
                         "the object is at infinity. Use 'angle' instead.")

    return member, rows


def _normalize_wavelengths(wavelengths_um: Sequence) -> list[tuple[float, float]]:
    """Accept wl or (wl, weight) for each wavelength (micrometres)."""
    rows = []
    for i, item in enumerate(_items("wavelengths", wavelengths_um), start=1):
        if isinstance(item, Real) and not isinstance(item, bool):
            wl, w = item, 1.0
        else:
            values = _items(f"wavelength {i}", item)
            if len(values) != 2:
                raise ValueError(f"Wavelength {i} must be wl or (wl, weight), got {item!r}")
            wl, w = values
        wl = _num(f"wavelength {i}", wl, positive=True)
        if wl > 100:
            raise ValueError(f"Wavelength {i} = {wl}: wavelengths are in micrometres "
                             f"(e.g. 0.55, not 550)")
        rows.append((wl, _num(f"wavelength {i} weight", w)))

    if not rows:
        raise ValueError("At least one wavelength is required")
    _check_weights("wavelength", [w for _, w in rows])
    return rows


def normalize_wavelengths(
    wavelengths_um: Sequence, primary: int,
) -> tuple[list[tuple[float, float]], int]:
    rows = _normalize_wavelengths(wavelengths_um)
    number = _num("primary wavelength", primary, positive=True)
    if not number.is_integer() or number > len(rows):
        raise ValueError(f"primary wavelength must be a whole number from 1 to {len(rows)}, got {primary!r}")
    return rows, int(number)


# ---- OpticStudio settings and readback ------------------------------------


def _enum(group: str, member: str):
    """Fetch a ZOS-API enum value, e.g. _enum('FieldType', 'Angle')."""
    import zospy as zp

    return getattr(getattr(zp.constants.SystemData, group), member)


def _object_at_infinity(z: "ZemaxSession") -> bool:
    thickness = float(z.lde.GetSurfaceAt(0).Thickness)
    return abs(thickness) >= INFINITE_OBJECT_DISTANCE


# ---- aperture ---------------------------------------------------------------
def set_aperture(z: "ZemaxSession", aperture_type: str = "entrance_pupil_diameter",
                 value: float | None = None) -> None:
    """Set the system aperture.

    aperture_type: one of APERTURE_TYPES (e.g. "entrance_pupil_diameter", "image_space_fnum")
    value:         the aperture value (EPD in lens units, F/#, NA, ...).
                   Not used for "float_by_stop_size".
    """
    member, value = normalize_aperture(aperture_type, value)
    apply_aperture(z, member, value)


def apply_aperture(z: "ZemaxSession", member: str, value: float | None) -> None:
    aperture = z.system_data.Aperture
    aperture.ApertureType = _enum("ZemaxApertureType", member)
    if member != "FloatByStopSize":
        aperture.ApertureValue = value


# ---- fields -----------------------------------------------------------------
def set_fields(z: "ZemaxSession", fields: Sequence, field_type: str = "angle") -> None:
    """Replace all fields.

    fields:     list of y, (x, y) or (x, y, weight)
    field_type: one of FIELD_TYPES (e.g. "angle" in degrees, "object_height" in lens units)
    """
    member, rows = normalize_fields(fields, field_type, object_at_infinity=_object_at_infinity(z))
    apply_fields(z, member, rows)


def apply_fields(z: "ZemaxSession", member: str, rows: Sequence) -> None:
    f = z.system_data.Fields
    f.SetFieldType(_enum("FieldType", member))

    # OpticStudio always keeps field 1, so: delete the rest, overwrite field 1, add the others.
    while int(f.NumberOfFields) > 1:
        if not f.RemoveField(int(f.NumberOfFields)):
            raise RuntimeError("OpticStudio could not remove an existing field")

    x, y, w = rows[0]
    first = f.GetField(1)
    first.X = x
    first.Y = y
    first.Weight = w

    for x, y, w in rows[1:]:
        if f.AddField(x, y, w) is None:
            raise RuntimeError(f"OpticStudio rejected field ({x}, {y})")


# ---- wavelengths ------------------------------------------------------------
def set_wavelengths(z: "ZemaxSession", wavelengths_um: Sequence, primary: int = 1) -> None:
    """Replace all wavelengths.

    wavelengths_um: list of wl or (wl, weight), in micrometres
    primary:        which wavelength is primary (1 = first in the list)
    """
    rows, primary = normalize_wavelengths(wavelengths_um, primary)
    apply_wavelengths(z, rows, primary)


def apply_wavelengths(z: "ZemaxSession", rows: Sequence, primary: int) -> None:
    wv = z.system_data.Wavelengths

    # OpticStudio always keeps wavelength 1, same approach as fields.
    while int(wv.NumberOfWavelengths) > 1:
        if not wv.RemoveWavelength(int(wv.NumberOfWavelengths)):
            raise RuntimeError("OpticStudio could not remove an existing wavelength")

    wl, w = rows[0]
    first = wv.GetWavelength(1)
    first.Wavelength = wl
    first.Weight = w

    for wl, w in rows[1:]:
        if wv.AddWavelength(wl, w) is None:
            raise RuntimeError(f"OpticStudio rejected wavelength {wl} µm")

    wv.GetWavelength(primary).MakePrimary()


def apply_system_settings(z: "ZemaxSession", design: "CheckedDesign") -> None:
    """Apply the system-level settings of a checked design after writing its surfaces."""
    z.system_data.TitleNotes.Title = design.title
    apply_aperture(z, *design.aperture)
    apply_fields(z, design.field_type, design.fields)
    apply_wavelengths(z, design.wavelengths, design.primary_wavelength)


# ---- read back (plain Python values, safe after the session closes) ---------
def aperture_summary(z: "ZemaxSession") -> dict:
    aperture = z.system_data.Aperture
    return {
        "aperture_type": str(aperture.ApertureType),
        "aperture_value": float(aperture.ApertureValue),
    }


def fields_table(z: "ZemaxSession") -> list[dict]:
    f = z.system_data.Fields
    field_type = str(f.GetFieldType())
    rows = []
    for i in range(1, int(f.NumberOfFields) + 1):
        field = f.GetField(i)
        rows.append({
            "number": i,
            "type": field_type,
            "x": float(field.X),
            "y": float(field.Y),
            "weight": float(field.Weight),
        })
    return rows


def wavelengths_table(z: "ZemaxSession") -> list[dict]:
    wv = z.system_data.Wavelengths
    rows = []
    for i in range(1, int(wv.NumberOfWavelengths) + 1):
        wavelength = wv.GetWavelength(i)
        rows.append({
            "number": i,
            "wavelength_um": float(wavelength.Wavelength),
            "weight": float(wavelength.Weight),
            "primary": bool(wavelength.IsPrimary),
        })
    return rows
