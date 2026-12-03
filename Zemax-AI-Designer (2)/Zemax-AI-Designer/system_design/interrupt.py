"""Add optics to the system that is already open in OpticStudio.

You normally don't edit this file. Write your edits in my_interrupt.py.
"""

from __future__ import annotations

import math
import shutil
import sys
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from system_design.configurations import (
    ConfiguredMirror,
    configure_mirrors,
    is_coordinate_break,
    preserve_configuration,
    select_configuration,
    travel_sign,
)
from system_design.design import PROJECT_ROOT, resolve_save_path
from system_design.geometry import surface_frame
from system_design.lens_builder import _write_surface
from system_design.optics import MirrorPose, Optic, orient_row
from system_design.session import ZemaxSession, ZemaxSessionError, find_surface
from system_design.settings import _num
from system_design.surfaces import INF, Surface

INFINITE = 1e9
ASPHERE_OPERANDS = {"PRAM", *(f"PAR{i}" for i in range(1, 9))}
GEOMETRY_OPERANDS = ASPHERE_OPERANDS | {"THIC", "CRVT"}


@dataclass(frozen=True)
class Placement:
    optic: Optic
    before: int | str
    gap_before: float | None = None
    poses: tuple[MirrorPose, ...] = ()


def place(
    optic: Optic, *, before: int | str, gap_before: float | None = None,
    mechanical_angles_deg: Iterable[float] | None = None,
    fold_angles_deg: Iterable[float] | None = None,
) -> Placement:
    """Put `optic` in front of surface `before` (its number, or the text in its Comment column).

    gap_before: mm from the previous surface to the optic's first surface.
                Leave it out to centre the optic in the existing gap.
    mechanical_angles_deg: galvo offsets about the nominal fold.
    fold_angles_deg: mirror tilt angles along the nominal fold direction.
    """
    if not isinstance(optic, Optic):
        raise ValueError("place() needs an optic first, e.g. place(singlet(focal_length=50), before=4).")
    if gap_before is not None and (isinstance(gap_before, bool) or not isinstance(gap_before, (int, float))
                                   or not math.isfinite(gap_before) or gap_before < 0):
        raise ValueError(f"gap_before must be 0 or more mm, got {gap_before!r}.")
    if mechanical_angles_deg is None and fold_angles_deg is None:
        return Placement(optic, before, gap_before)
    if mechanical_angles_deg is not None and fold_angles_deg is not None:
        raise ValueError("Select galvo offsets or alternate fold tilts for one optic.")
    scan = mechanical_angles_deg is not None
    nominal = optic.mirror_pose
    if nominal is None or scan != (nominal.scan_deg is not None):
        raise ValueError("Use mechanical_angles_deg with scan_mirror(), or fold_angles_deg with fold_mirror().")
    values = mechanical_angles_deg if scan else fold_angles_deg
    if isinstance(values, (str, bytes)):
        raise ValueError("Give mirror angles as a list in degrees, e.g. [-2, 0, 2].")
    try:
        angles = tuple(_num("mirror angle", value) for value in values)
    except TypeError as exc:
        raise ValueError("Give mirror angles as a list in degrees, e.g. [-2, 0, 2].") from exc
    if not angles or len(set(angles)) != len(angles):
        raise ValueError("Give at least one mirror angle and use each angle once.")
    sign = -1 if nominal.fold_deg < 0 else 1
    poses = tuple(replace(nominal, scan_deg=angle) if scan else replace(nominal, fold_deg=sign * angle)
                  for angle in angles)
    for pose in poses:
        pose.tilts()
    return Placement(optic.with_mirror_pose(nominal), before, gap_before, poses)


@dataclass(frozen=True)
class _Step:
    index: int
    name: str
    rows: tuple[Surface, ...]
    previous_thickness: float
    reflects: bool
    summary: str


# ---- Reading the open system -------------------------------------------------

def _beam_direction(lde, index: int) -> str | None:
    """Global direction of travel at surface `index`, e.g. '-Y'. None if OpticStudio can't say."""
    try:
        frame = surface_frame(lde, index)
    except Exception:
        return None
    if frame is None:
        return None
    sign = travel_sign(lde, index)
    direction = tuple(sign * value for value in frame.axis)
    axis = max(range(3), key=lambda i: abs(direction[i]))
    return f"{'+' if direction[axis] > 0 else '-'}{'XYZ'[axis]}"


# ---- Planning (no changes to OpticStudio) -------------------------------------

def _plan(lde, placement: Placement) -> _Step:
    """Work out the new rows from the current system without changing anything."""
    optic = placement.optic
    if optic.catalog and not optic.rows:
        raise ValueError(f"{optic.name}: the catalogue lens was not looked up yet.")
    index = find_surface(lde, placement.before)
    sign = travel_sign(lde, index)
    gap = float(lde.GetSurfaceAt(index - 1).Thickness) * sign
    if not math.isfinite(gap) or abs(gap) >= INFINITE:
        raise ValueError(f"{optic.name}: the distance before surface {index} is infinite. Pick a later surface.")

    length = optic.length_mm
    first = (gap - length) / 2 if placement.gap_before is None else float(placement.gap_before)
    rest = gap - first - length
    if first < 0 or rest < -1e-9:
        raise ValueError(f"{optic.name} is {length:g} mm long and does not fit in the {gap:g} mm gap "
                         f"before surface {index}. Use a smaller gap_before, a smaller optic, or another surface.")

    rest = max(rest, 0.0)  # Allow rounding at an exact fit.
    rows = optic.with_gap(rest).prescription_rows(sign)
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


def _catalog_results(system, vendor, focal_length=None, tolerance_mm=2.0):
    """Open the Lens Catalogs tool and run a search. The caller must call tool.Close()."""
    tool = system.Tools.OpenLensCatalogs()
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


def _resolve(system, optic: Optic, constants) -> Optic:
    """Turn a catalog_lens(...) into ordinary rows. Inserts the lens at the end, reads it, removes it."""
    if not optic.catalog:
        return optic
    vendor, part, reverse = optic.catalog
    print(f"Looking up {vendor} {part} in the lens catalogue...")
    lde = system.LDE
    at = int(lde.NumberOfSurfaces) - 1  # just before the image
    before_count = int(lde.NumberOfSurfaces)
    previous_thickness = float(lde.GetSurfaceAt(at - 1).Thickness)

    tool, lenses = _catalog_results(system, vendor)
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
        rows = [orient_row(row, -1) for row in rows]
    rows[-1] = replace(rows[-1], thickness=0.0)
    return Optic(optic.name, tuple(rows))


def search_catalog(vendor, focal_length=None, tolerance_mm=2.0, *, debug: bool = False) -> int:
    """List the stock lenses of one vendor, optionally near a focal length. Changes nothing."""
    try:
        with ZemaxSession("extension") as session:
            tool, lenses = _catalog_results(session.oss, vendor, focal_length, tolerance_mm)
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
    if is_coordinate_break(row):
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
            if is_coordinate_break(row):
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
        answer = input("\nSave the edited copy? Type y and press Enter: ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def _geometry(row, constants) -> tuple:
    """The values a placement can change on an existing editor row."""
    terms = ()
    if "even asph" in str(row.TypeName).lower():
        terms = tuple(float(row.GetSurfaceCell(getattr(constants.SurfaceColumn, f"Par{n}")).DoubleValue)
                      for n in range(1, 9))
    return float(row.Radius), float(row.Thickness), terms


def _inserted_start(step: _Step, steps: list[_Step]) -> int:
    return step.index + sum(len(other.rows) for other in steps if other.index < step.index)


def _check_configuration_conflicts(lde, mce, steps: list[_Step]) -> None:
    """Refuse an insertion whose geometry would be overridden by an existing operand."""
    first_fold = min((step.index for step in steps if step.reflects), default=int(lde.NumberOfSurfaces))
    gaps = {step.index - 1 for step in steps}
    for i in range(1, int(mce.NumberOfOperands) + 1):
        row = mce.GetOperandAt(i)
        kind = str(row.Type)
        if kind not in GEOMETRY_OPERANDS:
            continue
        surface = int(row.Param1)
        if kind == "THIC":
            conflict = surface in gaps or surface >= first_fold
        else:
            conflict = surface >= first_fold and (kind == "CRVT"
                        or "even asph" in str(lde.GetSurfaceAt(surface).TypeName).lower())
        if conflict:
            raise ValueError(f"Existing {kind} operand {i} on surface {surface} controls geometry "
                             "changed by this placement. Choose a different insertion point or lens.")

    signs = [travel_sign(lde, step.index) for step in steps]
    with preserve_configuration(mce):
        for number in range(1, int(mce.NumberOfConfigurations) + 1):
            select_configuration(mce, number)
            if any(travel_sign(lde, step.index) != sign for step, sign in zip(steps, signs)):
                raise ValueError(f"Configuration {number} changes beam direction before the insertion.")


def _preview_changes(lde, previous: list[tuple], steps: list[_Step], constants) -> None:
    print("\nChanges on the staged copy (mm):")
    for index, original in enumerate(previous):
        shift = sum(len(step.rows) for step in steps if step.index <= index)
        row = lde.GetSurfaceAt(index + shift)
        current = _geometry(row, constants)
        changes = [f"{name} {old:g} → {new:g}" for name, old, new in
                   zip(("radius", "spacing"), original[:2], current[:2]) if old != new]
        if original[2] != current[2]:
            changes.append(f"asphere coefficients {original[2]} → {current[2]}")
        if changes:
            print(f"  Surface {index} → {index + shift} ({row.Comment}): {', '.join(changes)}")

    for step in steps:
        start = _inserted_start(step, steps)
        for offset in range(len(step.rows)):
            row = lde.GetSurfaceAt(start + offset)
            print(f"  Added surface {start + offset}: {row.Comment} "
                  f"(R={float(row.Radius):g}, spacing={float(row.Thickness):g}, {row.Material or 'air'})")
        if step.reflects:
            direction = _beam_direction(lde, start + len(step.rows))
            if direction:
                print(f"  {step.name}: downstream frame points near global {direction}.")


def _save_copy(session: ZemaxSession, staged, output: Path) -> None:
    """Publish a complete new file. OpticStudio only writes inside the temporary folder."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".zemax-edit-", dir=output.parent) as directory:
        pending = Path(directory) / output.name
        session.save(pending, system=staged)
        with pending.open("rb") as source, output.open("xb") as destination:
            try:
                shutil.copyfileobj(source, destination)
                destination.flush()
            except BaseException:
                destination.close()
                output.unlink()
                raise


def _stage_edit(edit, *, ask_first: bool, save_as, preview_only: bool,
                base_configuration: int | None, debug: bool) -> int:
    """Run an edit on a staged session. A False result skips saving."""
    try:
        requested = resolve_save_path(save_as)
        print("Connecting to OpticStudio (Programming > Interactive Extension must say 'Waiting')...")
        with ZemaxSession("extension") as session:
            if session.oss.Mode != "Sequential":
                raise ZemaxSessionError("Open a sequential system in OpticStudio first.")
            if str(session.system_data.Units.LensUnits) != "Millimeters":
                raise ZemaxSessionError("This edit uses millimetres. Set Lens Units to mm in OpticStudio first.")
            model = Path(str(session.oss.SystemFile or "untitled.zmx"))
            copy_name = f"{model.stem}-edited-{uuid4().hex[:8]}{model.suffix or '.zmx'}"
            output = requested or (PROJECT_ROOT / "output" / "edits" / copy_name)
            if not preview_only and (output.resolve() == model.resolve() or output.exists()):
                raise FileExistsError(f"Choose a new filename for the edited copy. Already in use: {output}")

            print(f"Connected to: {model.name}")
            base = int(session.oss.MCE.CurrentConfiguration) if base_configuration is None else base_configuration
            with session.staged_session() as view:
                select_configuration(view.oss.MCE, base)
                result = edit(view)
                if preview_only or result is False:
                    return 0
                print(f"\nDestination: {output}")
                if ask_first and not _confirm():
                    print("Cancelled.")
                    return 0
                _save_copy(session, view.oss, output)
                print(f"Saved edited copy to {output}. Open it in OpticStudio to inspect the layout.")
        return 0
    except Exception as exc:
        if debug:
            raise
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _apply_placements(staged, placements) -> None:
    import zospy as zp

    lde, mce = staged.LDE, staged.MCE
    constants = zp.constants.Editors.LDE
    configured = any(p.poses for p in placements)
    resolved = [replace(p, optic=_resolve(staged, p.optic, constants)) for p in placements]
    steps = [_plan(lde, placement) for placement in resolved]
    if len({step.index for step in steps}) != len(steps):
        raise ValueError("Two optics are placed before the same surface. Run them one at a time.")
    if configured:
        _check_configuration_conflicts(lde, mce, steps)

    print("\nPlan:")
    for number, step in enumerate(steps, start=1):
        print(f"  {number}. {step.summary}")
    previous = [_geometry(lde.GetSurfaceAt(i), constants) for i in range(int(lde.NumberOfSurfaces))]
    notes = []
    for step in sorted(steps, key=lambda s: s.index, reverse=True):
        notes.extend(_apply_step(lde, step, constants))
    _preview_changes(lde, previous, steps, constants)
    if configured:
        mirrors = []
        for step, placement in zip(steps, resolved):
            if placement.poses:
                entry = _inserted_start(step, steps)
                mirrors.append(ConfiguredMirror(step.name, entry, travel_sign(lde, entry),
                                                placement.optic.mirror_pose, placement.poses))
        configure_mirrors(staged, mirrors, int(mce.CurrentConfiguration), zp.constants.Editors)
    for note in dict.fromkeys(notes):
        print(f"Note: {note}")


def apply(placements, *, ask_first: bool = True, save_as=None, preview_only: bool = False,
          base_configuration: int | None = None, debug: bool = False) -> int:
    """Preview edits on an isolated copy and optionally save it as a new lens."""
    placements = list(placements)
    if not placements:
        print("Nothing to do. Add place(...) lines to EDITS in my_interrupt.py.")
        return 0
    return _stage_edit(lambda view: _apply_placements(view.oss, placements), ask_first=ask_first,
                       save_as=save_as, preview_only=preview_only, base_configuration=base_configuration,
                       debug=debug)
