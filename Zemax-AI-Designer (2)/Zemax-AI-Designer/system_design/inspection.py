"""Snapshot, compare and export the alignment of sequential lenses."""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

from system_design.configurations import preserve_configuration, select_configuration
from system_design.geometry import aperture_outline, finite_number, lens_scale, surface_frame
from system_design.report import write_rows
from system_design.settings import aperture_summary, fields_table, wavelengths_table

FORMAT = "zemax-sequential-snapshot"
SCHEMA_VERSION = 1

SURFACE_PARAMETERS = {
    "CoordinateBreak": ("decenter_x", "decenter_y", "tilt_x", "tilt_y", "tilt_z", "order"),
    "DiffractionGrating": ("lines_per_um", "order"),
    "Paraxial": ("focal_length",),
    "EvenAspheric": tuple(f"asphere_term_{i}" for i in range(1, 9)),
}


def _label(lde, index: int) -> int | None:
    try:
        ok, label = lde.GetLabel(index)
    except TypeError:
        ok, label = lde.GetLabel(index, 0)
    return int(label) if ok and label > 0 else None


def _solves(row, parameter_cells: dict) -> dict:
    result = {}
    for name, cell in {
        "radius": row.RadiusCell, "spacing": row.ThicknessCell, **parameter_cells,
    }.items():
        kind = str(cell.Solve)
        if kind not in ("None", "None_", "Fixed"):
            result[name] = {"type": kind}
            if kind == "SurfacePickup":
                pickup = cell.GetSolveData()._S_SurfacePickup
                result[name].update(source_surface=int(pickup.Surface), source_column=str(pickup.Column),
                                    scale=finite_number(pickup.ScaleFactor), offset=finite_number(pickup.Offset))
    return result


def _tilt_decenter(row, scale: float) -> dict:
    data = row.TiltDecenterData
    if data.CoordinateReturnEnabled:
        return {"coordinate_return": str(data.CoordinateReturn),
                "return_to_surface": int(data.CoordinateReturnToSurface)}
    if not data.BeforeAfterSurfaceEnabled:
        return {}
    transforms = {}
    for section in ("Before", "After"):
        prefix = f"{section}Surface"
        values = {f"decenter_{axis.lower()}_mm": finite_number(getattr(data, f"{prefix}Decenter{axis}"), scale)
                  for axis in "XY"}
        values.update({f"tilt_{axis.lower()}_deg": finite_number(getattr(data, f"{prefix}Tilt{axis}"))
                       for axis in "XYZ"})
        if any(values.values()) or (section == "After" and str(data.AfterSurfaceMode) != "Explicit"):
            values["order"] = str(getattr(data, f"{prefix}Order"))
            if section == "After":
                values["mode"] = str(data.AfterSurfaceMode)
                values["mode_surface"] = int(data.AfterSurfaceModeSurface)
            transforms[section.lower()] = values
    return transforms


def _surface(lde, index: int, scale: float, columns) -> dict:
    row = lde.GetSurfaceAt(index)
    frame = surface_frame(lde, index, scale)
    mode = str(row.Type)
    cells = {name: row.GetSurfaceCell(getattr(columns, f"Par{i}"))
             for i, name in enumerate(SURFACE_PARAMETERS.get(mode, ()), start=1)}
    parameters = {}
    for name, cell in cells.items():
        raw = cell.IntegerValue if str(cell.DataType) == "Integer" else cell.DoubleValue
        parameters[name] = finite_number(raw, scale if name in ("decenter_x", "decenter_y", "focal_length") else 1.0)
    image = int(lde.NumberOfSurfaces) - 1
    return {
        "number": index,
        "label": _label(lde, index),
        "role": "image" if index == image else "object" if index == 0 else None,
        "comment": str(row.Comment or ""),
        "type": mode,
        "material": str(row.Material or ""),
        "coating": str(row.Coating or ""),
        "stop": bool(row.IsStop),
        "ignored": bool(row.TypeData.IgnoreSurface),
        "global_reference": bool(row.TypeData.IsGlobalCoordinateReference),
        "radius_mm": finite_number(row.Radius, scale),
        "spacing_mm": finite_number(row.Thickness, scale),
        "clear_semi_diameter_mm": finite_number(row.SemiDiameter, scale),
        "mechanical_semi_diameter_mm": finite_number(row.MechanicalSemiDiameter, scale),
        "conic": finite_number(row.Conic),
        "aperture": aperture_outline(row, scale),
        "parameters": parameters,
        "tilt_decenter": _tilt_decenter(row, scale),
        "solves": _solves(row, cells),
        "vertex_mm": list(frame.origin) if frame else None,
        "local_to_global": list(frame.rotation) if frame else None,
    }


def capture_snapshot(session, source: dict, *, configuration=None, all_configurations: bool = False) -> dict:
    """Read each selected lens configuration into plain, serializable Python data."""
    if session.oss.Mode != "Sequential":
        raise ValueError("Inspect requires a sequential lens.")
    if configuration is not None and all_configurations:
        raise ValueError("Select one configuration or all configurations.")
    import zospy as zp

    mce = session.oss.MCE
    active = int(mce.CurrentConfiguration)
    count = int(mce.NumberOfConfigurations)
    numbers = range(1, count + 1) if all_configurations else (active if configuration is None else configuration,)
    scale = lens_scale(session.system_data)
    columns = zp.constants.Editors.LDE.SurfaceColumn
    configs = []
    with preserve_configuration(mce):
        for number in numbers:
            select_configuration(mce, number)
            configs.append({
                "number": number,
                "lens_units": str(session.system_data.Units.LensUnits),
                "aperture": aperture_summary(session),
                "fields": fields_table(session),
                "wavelengths": wavelengths_table(session),
                "surfaces": [_surface(session.lde, i, scale, columns)
                             for i in range(int(session.lde.NumberOfSurfaces))],
            })
    return {
        "format": FORMAT, "version": SCHEMA_VERSION, "source": source,
        "active_configuration": active, "configuration_count": count, "configurations": configs,
    }


def write_json(path: Path, value) -> None:
    if path.suffix.lower() != ".json":
        raise ValueError(f"Choose a .json report filename: {path}")
    content = json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def read_snapshot(path: Path) -> dict:
    with path.open(encoding="utf-8-sig") as stream:
        snapshot = json.load(stream)
    if (not isinstance(snapshot, dict) or snapshot.get("format") != FORMAT
            or snapshot.get("version") != SCHEMA_VERSION or not isinstance(snapshot.get("source"), dict)
            or not isinstance(snapshot.get("configurations"), list) or not snapshot["configurations"]):
        raise ValueError(f"{path} is not a version {SCHEMA_VERSION} lens snapshot. Run inspect to create one.")
    return snapshot


def alignment_sheet(snapshot: dict, output: Path) -> None:
    """Write a surface station and orientation table for the captured configurations."""
    if output.suffix.lower() != ".csv":
        raise ValueError(f"Choose a .csv alignment sheet filename: {output}")
    rows = []
    for config in snapshot["configurations"]:
        reference = next((row["number"] for row in config["surfaces"] if row["global_reference"]), None)
        for row in config["surfaces"]:
            x, y, z = row["vertex_mm"] or (None, None, None)
            r = row["local_to_global"] or [None] * 9
            rows.append({
                "configuration": config["number"], "global_reference_surface": reference,
                "surface": row["number"], "comment": row["comment"], "type": row["type"],
                "ignored": row["ignored"], "vertex_x_mm": x, "vertex_y_mm": y, "vertex_z_mm": z,
                "local_z_axis_x": r[2], "local_z_axis_y": r[5], "local_z_axis_z": r[8],
                "local_x_axis_x": r[0], "local_x_axis_y": r[3], "local_x_axis_z": r[6],
                "spacing_mm": row["spacing_mm"], "clear_semi_diameter_mm": row["clear_semi_diameter_mm"],
                "mechanical_semi_diameter_mm": row["mechanical_semi_diameter_mm"], "material": row["material"],
            })
    write_rows(output, rows)


def _changes(before, after, key: str):
    if isinstance(before, dict) and isinstance(after, dict):
        for name in sorted(before.keys() | after.keys()):
            yield from _changes(before.get(name), after.get(name), f"{key}.{name}")
        return
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        for i, (old, new) in enumerate(zip(before, after), start=1):
            yield from _changes(old, new, f"{key}[{i}]")
        return
    if type(before) in (float, int) and type(after) in (float, int):
        if math.isclose(before, after, abs_tol=1e-9, rel_tol=1e-10):
            return
    elif type(before) is type(after) and before == after:
        return
    yield {"kind": "changed", "property": key, "before": before, "after": after}


def _pairs(before: list[dict], after: list[dict], same_file: bool):
    """Match object/image roles, persisted labels, and unique surface comments."""
    old = {row["number"]: row for row in before}
    new = {row["number"]: row for row in after}
    keys = ("role", "label", "comment") if same_file else ("role", "comment")
    pairs = []
    for key in keys:
        old_counts = Counter(row[key] for row in old.values() if row.get(key))
        new_counts = Counter(row[key] for row in new.values() if row.get(key))
        candidates = {row[key]: i for i, row in new.items() if row.get(key) and new_counts[row[key]] == 1}
        for i, row in list(old.items()):
            value = row.get(key)
            if old_counts[value] == 1 and value in candidates:
                pairs.append((old.pop(i), new.pop(candidates[value])))
    # Index is useful for unnamed rows when the remaining surface types and
    # numbers line up. After insertions, unmatched rows stay explicit.
    if len(before) == len(after):
        for i in sorted(old.keys() & new.keys()):
            if not old[i]["comment"] and not new[i]["comment"] and old[i]["type"] == new[i]["type"]:
                pairs.append((old.pop(i), new.pop(i)))
    return pairs, list(old.values()), list(new.values())


def compare_snapshots(before: dict, after: dict) -> list[dict]:
    old_configs = {conf["number"]: conf for conf in before["configurations"]}
    new_configs = {conf["number"]: conf for conf in after["configurations"]}
    old_source = before.get("source", {}).get("file")
    same_file = bool(old_source and old_source == after.get("source", {}).get("file"))
    changes = list(_changes(before.get("configuration_count"), after.get("configuration_count"), "configuration_count"))
    for number in sorted(old_configs.keys() | new_configs.keys()):
        old, new = old_configs.get(number), new_configs.get(number)
        key = f"configuration {number}"
        if old is None or new is None:
            kind = "added" if old is None else "removed"
            changes.append({"kind": kind, "property": key, "before": bool(old), "after": bool(new)})
            continue
        for section in ("lens_units", "aperture", "fields", "wavelengths"):
            changes.extend(_changes(old[section], new[section], f"{key}.{section}"))
        pairs, removed, added = _pairs(old["surfaces"], new["surfaces"], same_file)
        for a, b in sorted(pairs, key=lambda pair: pair[0]["number"]):
            name = a["comment"] or a["role"] or a["type"]
            section = f"{key}.surface {a['number']} ({name})"
            # Number changes are useful even when the native prescription is identical.
            left = {k: v for k, v in a.items() if k != "label"}
            right = {k: v for k, v in b.items() if k != "label"}
            changes.extend(_changes(left, right, section))
        for kind, rows in (("removed", removed), ("added", added)):
            for row in rows:
                name = row["comment"] or row["role"] or row["type"]
                changes.append({"kind": kind, "property": f"{key}.surface {row['number']} ({name})",
                                "before": row if kind == "removed" else None,
                                "after": row if kind == "added" else None})
    return changes
