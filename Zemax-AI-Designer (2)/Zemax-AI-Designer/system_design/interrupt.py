"""Add optics to the system that is already open in OpticStudio.

You normally don't edit this file. Write your edits in my_interrupt.py.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass, replace

from system_design.design import resolve_save_path
from system_design.lens_builder import _write_surface
from system_design.optics import Optic
from system_design.session import ZemaxSession, ZemaxSessionError
from system_design.surfaces import INF, Surface

INFINITE = 1e9


@dataclass(frozen=True)
class Placement:
    optic: Optic
    before: int | str
    gap_before: float | None = None


def place(optic: Optic, *, before: int | str, gap_before: float | None = None) -> Placement:
    """Put `optic` in front of surface `before` (its number, or the text in its Comment column).

    gap_before: mm from the previous surface to the optic's first surface.
                Leave it out to centre the optic in the existing gap.
    Surfaces after the optic stay where they were.
    """
    if not isinstance(optic, Optic):
        raise ValueError("place() needs an optic first, e.g. place(singlet(focal_length=50), before=4).")
    if gap_before is not None and (not isinstance(gap_before, (int, float)) or gap_before < 0):
        raise ValueError(f"gap_before must be 0 or more mm, got {gap_before!r}.")
    return Placement(optic, before, gap_before)


@dataclass(frozen=True)
class _Step:
    index: int
    name: str
    rows: tuple
    previous_thickness: float
    reflects: bool
    summary: str


# ---- Reading the open system -------------------------------------------------

def _is_break(row) -> bool:
    return "coordinate" in str(row.TypeName).lower()


def _find_surface(lde, target) -> int:
    count = int(lde.NumberOfSurfaces)
    if isinstance(target, str) and target.strip().isdigit():
        target = int(target)
    if isinstance(target, int) and not isinstance(target, bool):
        index = target
    elif isinstance(target, str):
        wanted = target.strip().casefold()
        matches = [i for i in range(count) if str(lde.GetSurfaceAt(i).Comment).strip().casefold() == wanted]
        if not matches:
            raise ValueError(f"No surface has the comment {target!r}. Check the Comment column, or use its number.")
        if len(matches) > 1:
            raise ValueError(f"Surfaces {matches} all have the comment {target!r}. Use a surface number instead.")
        index = matches[0]
    else:
        raise ValueError(f"before= must be a surface number or Comment text, got {target!r}.")
    if not 1 <= index <= count - 1:
        raise ValueError(f"before={target!r}: pick a surface from 1 to {count - 1} ({count - 1} is the image).")
    return index


def _travel_sign(lde, index: int) -> int:
    """+1 if light moves along local +Z just before `index`, -1 after an odd number of mirrors."""
    mirrors = sum(str(lde.GetSurfaceAt(i).Material).strip().upper() == "MIRROR" for i in range(1, index))
    return -1 if mirrors % 2 else 1


def _beam_direction(lde, index: int) -> str | None:
    """Global direction of travel at surface `index`, e.g. '-Y'. None if OpticStudio can't say."""
    try:
        ok, _r11, _r12, r13, _r21, _r22, r23, _r31, _r32, r33, *_ = lde.GetGlobalMatrix(index, *([0.0] * 12))
    except Exception:
        return None
    if not ok:
        return None
    sign = _travel_sign(lde, index)
    direction = (sign * r13, sign * r23, sign * r33)
    axis = max(range(3), key=lambda i: abs(direction[i]))
    return f"{'+' if direction[axis] > 0 else '-'}{'XYZ'[axis]}"


# ---- Planning (no changes to OpticStudio) -------------------------------------

def _turned_round(row, sign: int):
    """Rewrite a row for light travelling along -Z (after an odd number of mirrors)."""
    if sign == 1:
        return row
    if row.kind == "coordinate_break":
        # Mirror image along Z: tilts about X and Y change sign, so "+y" still means +Y.
        return replace(row, thickness=-row.thickness, tilt_x=-row.tilt_x, tilt_y=-row.tilt_y)
    radius = row.radius if math.isinf(row.radius) else -row.radius
    return replace(row, radius=radius, thickness=-row.thickness,
                   coefficients=tuple(-term for term in row.coefficients))


def _plan(lde, placement: Placement) -> _Step:
    """Work out the new rows from the current system without changing anything."""
    optic = placement.optic
    if optic.catalog and not optic.rows:
        raise ValueError(f"{optic.name}: the catalogue lens was not looked up yet.")
    index = _find_surface(lde, placement.before)
    sign = _travel_sign(lde, index)
    gap = float(lde.GetSurfaceAt(index - 1).Thickness) * sign
    if not math.isfinite(gap) or abs(gap) >= INFINITE:
        raise ValueError(f"{optic.name}: the distance before surface {index} is infinite. Pick a later surface.")

    length = optic.length_mm
    first = (gap - length) / 2 if placement.gap_before is None else float(placement.gap_before)
    rest = gap - first - length
    if first < 0 or rest < -1e-9:
        raise ValueError(f"{optic.name} is {length:g} mm long and does not fit in the {gap:g} mm gap "
                         f"before surface {index}. Use a smaller gap_before, a smaller optic, or another surface.")

    rows = list(optic.rows)
    rows[-1] = replace(rows[-1], thickness=-rest if optic.reflects else rest)
    rows = tuple(_turned_round(row, sign) for row in rows)
    summary = (f"{optic.name}: {first:g} mm after surface {index - 1}, {length:g} mm long, "
               f"then {rest:g} mm to the old surface {index} ({len(rows)} new rows)")
    if optic.reflects:
        summary += ", turns the beam"
    return _Step(index, optic.name, rows, first * sign, optic.reflects, summary)


# ---- Vendor lens catalogues ---------------------------------------------------

def _attr(obj, *names, default=None):
    for name in names:
        if hasattr(obj, name):
            return getattr(obj, name)
    return default


def _lens_name(lens) -> str:
    return str(_attr(lens, "LensName", "Name", "PartNumber", default="?")).strip()


def _catalog_results(session, vendor, focal_length=None, tolerance_mm=2.0):
    """Open the Lens Catalogs tool and run a search. The caller must call tool.Close()."""
    tool = session.tools.OpenLensCatalogs()
    if tool is None:
        raise RuntimeError("Could not open Lens Catalogs. Close any other tool window in OpticStudio and retry.")
    try:
        vendors = None
        for name in ("GetAvailableVendors", "AvailableVendors"):
            found = getattr(tool, name, None)
            if found is not None:
                vendors = [str(v) for v in (found() if callable(found) else found)]
                break
        chosen = vendor
        if vendors:
            chosen = next((v for v in vendors if v.casefold() == str(vendor).casefold()), None)
            if chosen is None:
                raise ValueError(f"OpticStudio has no lens vendor {vendor!r}. Available: {', '.join(vendors)}")
        tool.SelectedVendor = chosen
        if focal_length is not None:
            tool.UseEFL = True
            tool.MinEFL = float(focal_length) - float(tolerance_mm)
            tool.MaxEFL = float(focal_length) + float(tolerance_mm)
        tool.RunAndWaitForCompletion()

        count = int(_attr(tool, "MatchesFound", "NumberOfResults", "NumberOfMatches", default=0))
        lenses, seen = [], set()
        for i in range(count + 1):  # accepts 0- or 1-based numbering
            try:
                lens = tool.GetResult(i)
            except Exception:
                continue
            if lens is None or _lens_name(lens) in seen:
                continue
            seen.add(_lens_name(lens))
            lenses.append(lens)
        return tool, lenses
    except Exception:
        tool.Close()
        raise


def _remove_rows(lde, index: int, count: int) -> None:
    if hasattr(lde, "RemoveSurfacesAt"):
        lde.RemoveSurfacesAt(index, count)
    else:
        for _ in range(count):
            lde.RemoveSurfaceAt(index)


def _read_row(row, constants, name: str) -> Surface:
    radius = float(row.Radius)
    radius = INF if not math.isfinite(radius) or radius == 0 else radius
    semi = float(row.SemiDiameter)
    common = dict(name=name, radius=radius, thickness=float(row.Thickness), material=str(row.Material).strip(),
                  conic=float(row.Conic), semi_diameter=semi if semi > 0 else None)
    kind = str(row.TypeName).lower()
    if "even asph" in kind:
        terms = tuple(float(row.GetSurfaceCell(getattr(constants.SurfaceColumn, f"Par{n}")).DoubleValue)
                      for n in range(1, 9))
        return Surface(kind="even_asphere", coefficients=terms, **common)
    if "standard" in kind:
        return Surface(**common)
    raise ValueError(f"{name}: catalogue surface type {row.TypeName!r} is not supported yet.")


def _resolve(session, optic: Optic, constants) -> Optic:
    """Turn a catalog_lens(...) into ordinary rows. Inserts the lens at the end, reads it, removes it."""
    if not optic.catalog:
        return optic
    vendor, part, reverse = optic.catalog
    print(f"Looking up {vendor} {part} in the lens catalogue...")
    lde = session.lde
    at = int(lde.NumberOfSurfaces) - 1  # just before the image
    before_count = int(lde.NumberOfSurfaces)
    previous_thickness = float(lde.GetSurfaceAt(at - 1).Thickness)

    tool, lenses = _catalog_results(session, vendor)
    try:
        lens = next((item for item in lenses if _lens_name(item).casefold() == part.casefold()), None)
        if lens is None:
            close = [_lens_name(item) for item in lenses if part.casefold()[:4] in _lens_name(item).casefold()][:10]
            hint = f" Similar: {', '.join(close)}." if close else " Use SEARCH_CATALOG in my_interrupt.py to list them."
            raise ValueError(f"{vendor} has no lens called {part!r}.{hint}")
        if not lens.InsertLensSeq(at, bool(reverse), True):
            raise RuntimeError(f"OpticStudio could not insert {vendor} {part}.")
    finally:
        tool.Close()

    added = int(lde.NumberOfSurfaces) - before_count
    try:
        if added < 1:
            raise RuntimeError(f"Inserting {vendor} {part} added no surfaces.")
        rows = [_read_row(lde.GetSurfaceAt(at + i), constants, f"{optic.name} surface {i + 1}")
                for i in range(added)]
    finally:
        if added > 0:
            _remove_rows(lde, at, added)
        lde.GetSurfaceAt(at - 1).Thickness = previous_thickness

    if sum(row.thickness for row in rows[:-1]) < 0:  # inserted after a mirror: undo the turn-round
        rows = [_turned_round(row, -1) for row in rows]
    rows[-1] = replace(rows[-1], thickness=0.0)
    return Optic(optic.name, tuple(rows))


def search_catalog(vendor, focal_length=None, tolerance_mm=2.0, *, debug: bool = False) -> int:
    """List the stock lenses of one vendor, optionally near a focal length. Changes nothing."""
    try:
        with ZemaxSession("extension") as session:
            tool, lenses = _catalog_results(session, vendor, focal_length, tolerance_mm)
            try:
                near = "" if focal_length is None else f" with EFL {focal_length:g} ± {tolerance_mm:g} mm"
                print(f"{len(lenses)} lenses from {vendor}{near}:")
                for lens in lenses[:300]:
                    efl = _attr(lens, "EFL", "Efl", default="")
                    efl = f"EFL {float(efl):8.2f} mm" if efl != "" else ""
                    print(f"  {_lens_name(lens):<22} {efl}  {_attr(lens, 'Description', default='')}")
                if len(lenses) > 300:
                    print("  ... narrow the search with a focal length.")
                print('\nUse one with: place(catalog_lens("VENDOR", "PART"), before=...)')
            finally:
                tool.Close()
        return 0
    except Exception as exc:
        if debug:
            raise
        print(f"Error: {exc}", file=sys.stderr)
        return 1


# ---- Applying -----------------------------------------------------------------

def _flip(row, constants) -> None:
    """A mirror reverses the direction of travel, so later thicknesses and curvatures change sign."""
    row.Thickness = -float(row.Thickness)
    if _is_break(row):
        return
    radius = float(row.Radius)
    if math.isfinite(radius) and radius != 0.0:
        row.Radius = -radius
    if "even asph" in str(row.TypeName).lower():
        for number in range(1, 9):
            cell = row.GetSurfaceCell(getattr(constants.SurfaceColumn, f"Par{number}"))
            cell.DoubleValue = -float(cell.DoubleValue)


def _apply_step(lde, step: _Step, constants) -> list[str]:
    notes = []
    if step.reflects:
        for i in range(step.index, int(lde.NumberOfSurfaces)):
            row = lde.GetSurfaceAt(i)
            if _is_break(row):
                notes.append(f"Surface {i} is a coordinate break after {step.name}. Check its tilt in the layout.")
            _flip(row, constants)
    for offset in range(len(step.rows)):
        if lde.InsertNewSurfaceAt(step.index + offset) is None:
            raise RuntimeError(f"OpticStudio could not insert a row at surface {step.index + offset}.")
    for offset, row in enumerate(step.rows):
        _write_surface(lde.GetSurfaceAt(step.index + offset), row, constants)
    lde.GetSurfaceAt(step.index - 1).Thickness = step.previous_thickness
    return notes


def _confirm() -> bool:
    try:
        answer = input("\nApply these changes in OpticStudio? Type y and press Enter: ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def apply(placements, *, ask_first: bool = True, save_as=None, debug: bool = False) -> int:
    """Check every placement, show the plan, then insert the optics into the open system."""
    placements = list(placements)
    if not placements:
        print("Nothing to do. Add place(...) lines to EDITS in my_interrupt.py.")
        return 0
    try:
        output = resolve_save_path(save_as)
        print("Connecting to OpticStudio (Programming > Interactive Extension must say 'Waiting')...")
        with ZemaxSession("extension") as session:
            import zospy as zp

            print(f"Connected to: {session.oss.SystemFile or 'an unsaved system'}\n")
            if session.oss.Mode != "Sequential":
                raise ZemaxSessionError("Open a sequential system in OpticStudio first.")
            lde = session.lde
            constants = zp.constants.Editors.LDE

            placements = [replace(p, optic=_resolve(session, p.optic, constants)) for p in placements]
            steps = [_plan(lde, placement) for placement in placements]  # all checks before any change
            indices = [step.index for step in steps]
            if len(set(indices)) != len(indices):
                raise ValueError("Two optics are placed before the same surface. Run them one at a time.")

            print("Plan:")
            for number, step in enumerate(steps, start=1):
                print(f"  {number}. {step.summary}")
            if ask_first and not _confirm():
                print("Cancelled. Nothing was changed.")
                return 0

            notes = []
            for step in sorted(steps, key=lambda s: s.index, reverse=True):  # keeps numbers valid
                notes += _apply_step(lde, step, constants)

            print("\nLens Data Editor now:")
            for row in session.surface_table():
                print(f"  {row['surface']:>3}  {row['type']:<16} {row['comment']:<32} "
                      f"R={row['radius']:<10.4g} t={row['thickness']:<10.4g} {row['material']}")

            for step in steps:
                if not step.reflects:
                    continue
                last = step.rows[-1].name.strip().casefold()
                for i in range(int(lde.NumberOfSurfaces) - 1):
                    if str(lde.GetSurfaceAt(i).Comment).strip().casefold() == last:
                        direction = _beam_direction(lde, i + 1)
                        if direction:
                            print(f"{step.name}: beam now travels along global {direction}")
            for note in dict.fromkeys(notes):
                print(f"Note: {note}")
            if output is not None:
                session.save(output)
                print(f"Saved to {output}")
            print("\nDone. Click 'Update: All Windows' or refresh the 3D Layout in OpticStudio.")
        return 0
    except Exception as exc:
        if debug:
            raise
        print(f"Error: {exc}", file=sys.stderr)
        return 1