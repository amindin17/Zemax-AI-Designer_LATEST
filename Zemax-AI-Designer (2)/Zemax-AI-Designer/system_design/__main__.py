"""List, check, build and analyse designs from one command line."""

from __future__ import annotations

import argparse
import runpy
import sys
from dataclasses import replace
from math import isfinite
from pathlib import Path

from system_design.design import PROJECT_ROOT, resolve_save_path
from system_design.lens_builder import Design, run, validate
from system_design.session import VALID_MODES, ZemaxSession, read_lens

DESIGNS_DIR = PROJECT_ROOT / "my_designs"
POLYGON_PATH = DESIGNS_DIR / "polygon_scanner.py"
INTERFEROMETER_PATH = DESIGNS_DIR / "interferometer" / "design.py"
NONSEQUENTIAL_PATHS = (POLYGON_PATH, INTERFEROMETER_PATH)
DEFAULT_OPTOS_ANGLES = (-3.0, 0.0, 3.0)


def _examples() -> dict[str, Path]:
    # Small designs are single files. Designs with companion analyses get a folder.
    examples = {path.stem: path for path in DESIGNS_DIR.iterdir()
                if path.suffix in (".py", ".json") and not path.name.startswith("_")}
    examples.update({path.parent.name: path for path in DESIGNS_DIR.glob("*/design.py")
                     if not path.parent.name.startswith("_")})
    return dict(sorted(examples.items(), key=lambda item: item[0].casefold()))


def _design_path(selection: str) -> Path:
    path = Path(selection).expanduser()
    if path.suffix.lower() in (".py", ".json") and path.is_file():
        return path.resolve()
    if len(path.parts) == 1:
        name = path.stem if path.suffix.lower() in (".py", ".json") else path.name
        for label, example in _examples().items():
            if label.casefold() == name.casefold():
                return example
    raise ValueError(f"Cannot find design {selection!r}. Run python -m system_design list "
                     "or pass a Python design or JSON recipe path.")


def _load_design(path: Path) -> Design:
    if path.suffix.lower() == ".json":
        from system_design.recipes import load_recipe

        return load_recipe(path)

    # Import the prescription while leaving its __main__ block inactive.
    try:
        namespace = runpy.run_path(str(path), run_name="__zemax_design__")
    except SystemExit as exc:
        raise ValueError(f"The design script stopped while loading: {exc}") from exc
    design = namespace.get("design")
    if not isinstance(design, Design):
        raise ValueError("Define a variable named design using Design(...).")
    return design


def _preview(design: Design) -> None:
    checked = validate(design)
    prescription = checked.prescription
    print(f"  {checked.title}")
    for name, index in prescription.names.items():
        marker = " (stop)" if index == prescription.stop_index else ""
        print(f"  {index:>3}  {name}{marker}")
    print(f"  Fields: {len(checked.fields)}. Wavelengths: {len(checked.wavelengths)}.")
    if checked.ray_planes:
        print("  Ray checks: " + ", ".join(checked.ray_planes))
    if checked.save_path is not None:
        print(f"  Save to: {checked.save_path}")
    for note in prescription.notes:
        print(f"  Note: {note}")


def _angle_list(text: str) -> tuple[float, ...]:
    try:
        angles = tuple(float(value) for value in text.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use comma-separated angles, for example -2,0,2.") from exc
    if not all(isfinite(angle) for angle in angles):
        raise argparse.ArgumentTypeError("Use finite angles in degrees.")
    return angles


def _mtf_target(text: str) -> tuple[float, float]:
    try:
        frequency, minimum = text.split("=")
        return float(frequency), float(minimum)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use frequency=minimum, for example 50=0.30.") from exc


def _check_or_build(path: Path, args: argparse.Namespace) -> int:
    check = args.command == "check"

    if path == POLYGON_PATH:
        from my_designs import polygon_scanner

        angles = args.angles_deg or polygon_scanner.POLYGON_ANGLES_DEG
        if args.angle_deg is not None:
            angles = (args.angle_deg,)
        if check:
            polygon_scanner.preview(angles)
        else:
            output = resolve_save_path(args.save_as or polygon_scanner.DEFAULT_OUTPUT)
            polygon_scanner.build(angles, output, args.mode)
        return 0

    if args.angle_deg is not None or args.angles_deg is not None:
        raise ValueError("--angle-deg and --angles-deg are for polygon_scanner.")

    if path == INTERFEROMETER_PATH:
        from my_designs.interferometer import design as interferometer

        states = interferometer.make_configurations()
        if check:
            interferometer.preview(states)
        else:
            output = resolve_save_path(args.save_as or interferometer.DEFAULT_OUTPUT)
            interferometer.build(states, output, args.mode)
        return 0

    design = _load_design(path)
    if check:
        _preview(design)
        return 0
    if args.save_as is not None:
        design = replace(design, save_as=args.save_as)
    return run(design, mode=args.mode, debug=args.debug)


def _analyze(args: argparse.Namespace) -> int:
    from system_design.configurations import select_configuration
    from system_design.lens_builder import write_prescription
    from system_design.report import export_report, pupil_grid
    from system_design.settings import apply_system_settings

    pupil_grid(args.pupil_grid)
    path = Path(args.design).expanduser()
    if path.suffix.lower() in (".zmx", ".zos"):
        if not path.is_file():
            raise ValueError(f"Lens file does not exist: {path}")
        design = None
    else:
        path = _design_path(args.design)
        if path in NONSEQUENTIAL_PATHS:
            raise ValueError("Select a sequential design. Use fringes for the Michelson model.")
        design = validate(_load_design(path))
    output = args.output_dir or PROJECT_ROOT / "output" / "analysis" / path.stem
    with ZemaxSession("standalone") as session:
        if design is None:
            session.load(path)
        else:
            write_prescription(session, design.prescription)
            apply_system_settings(session, design)
        if args.configuration is not None:
            select_configuration(session.oss.MCE, args.configuration)
        return export_report(session, output, first=args.first, last=args.last,
                             samples_across=args.pupil_grid, field=args.field, wave=args.wave,
                             diffraction=args.diffraction, all_configurations=args.all_configurations,
                             mirror=args.mirror)


def _add_mirror(args: argparse.Namespace) -> int:
    from system_design.interrupt import apply, place
    from system_design.optics import fold_mirror, scan_mirror

    if args.kind == "galvo":
        optic = scan_mirror(fold_angle=args.nominal_tilt_deg, turn=args.turn,
                            clear_radius=args.clear_radius_mm, name=args.name or "scan mirror")
        placement = place(optic, before=args.before, gap_before=args.gap_before_mm,
                          mechanical_angles_deg=args.angles_deg)
    else:
        optic = fold_mirror(angle=args.nominal_tilt_deg, turn=args.turn,
                            clear_radius=args.clear_radius_mm, name=args.name or "fold mirror")
        placement = place(optic, before=args.before, gap_before=args.gap_before_mm,
                          fold_angles_deg=args.angles_deg)
    return apply([placement], ask_first=not args.yes, save_as=args.save_as, preview_only=args.preview,
                 base_configuration=args.base_configuration, debug=args.debug)


def _inspect(args: argparse.Namespace) -> int:
    from system_design.inspection import alignment_sheet, capture_snapshot, write_json

    with read_lens(args.lens, isolate=args.all_configurations or args.configuration is not None) as (session, source):
        snapshot = capture_snapshot(session, source, configuration=args.configuration,
                                    all_configurations=args.all_configurations)
    name = Path(source["file"]).stem or "untitled"
    output = args.output or PROJECT_ROOT / "output" / "inspection" / f"{name}.json"
    write_json(output, snapshot)
    print(f"Saved {len(snapshot['configurations'])} configuration(s) to {output}")
    if args.alignment_csv is not None:
        alignment_sheet(snapshot, args.alignment_csv)
        print(f"Saved alignment sheet to {args.alignment_csv}")
    return 0


def _compare(args: argparse.Namespace) -> int:
    from system_design.inspection import compare_snapshots, read_snapshot, write_json

    before, after = read_snapshot(args.before), read_snapshot(args.after)
    changes = compare_snapshots(before, after)
    for change in changes:
        label = change["property"]
        if change["kind"] in ("added", "removed"):
            print(f"{change['kind'].capitalize()} {label}")
        else:
            print(f"{label}: {change['before']!r} -> {change['after']!r}")
    print(f"{len(changes)} change(s).")
    if args.output is not None:
        write_json(args.output, {"before": before["source"], "after": after["source"], "changes": changes})
        print(f"Saved {args.output}")
    return 0


def _diagnose(args: argparse.Namespace) -> int:
    from system_design.diagnostics import export_diagnostics

    with read_lens(args.lens, isolate=args.all_configurations or args.configuration is not None) as (session, source):
        name = Path(source["file"]).stem or "untitled"
        output = args.output_dir or PROJECT_ROOT / "output" / "diagnostics" / name
        return export_diagnostics(session, output, surface=args.surface, samples_across=args.pupil_grid,
                                  configuration=args.configuration, all_configurations=args.all_configurations,
                                  field=args.field, wave=args.wave, mirror=args.mirror, plot=args.plot)


def _parser() -> argparse.ArgumentParser:
    from my_designs._relay_sensitivity import DEFAULT_SPANS
    from system_design.image_quality import SAMPLINGS

    parser = argparse.ArgumentParser(
        prog="python -m system_design",
        description="Build, edit and measure optical systems in OpticStudio.",
    )
    parser.add_argument("--debug", action="store_true", help="Show Python tracebacks.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List the example designs.")
    check = commands.add_parser("check", help="Preview and validate designs without OpticStudio.")
    check.add_argument("design", nargs="?", help="Example name or .py/.json file. Omit to check all examples.")
    build = commands.add_parser("build", help="Build a model and open it in OpticStudio.")
    build.add_argument("design", help="Example name or .py/.json file.")
    build.add_argument("--save-as", type=Path, help="Override the design's .zmx or .zos output path.")
    doctor = commands.add_parser("doctor", help="Test the OpticStudio connection without editing the model.")
    for command in (build, doctor):
        command.add_argument("--mode", choices=VALID_MODES, default="extension",
                             help="Use the open GUI (default) or launch a separate instance.")
    for command in (check, build):
        angles = command.add_mutually_exclusive_group()
        angles.add_argument("--angle-deg", type=float, help="Use one mechanical polygon angle.")
        angles.add_argument("--angles-deg", type=_angle_list, help="Use several polygon angles, e.g. 0,-2,2.")

    mirror = commands.add_parser("add-mirror", help="Stage a fold or galvo with optional mirror configurations.")
    mirror.add_argument("kind", choices=("galvo", "fold"))
    mirror.add_argument("--before", required=True, help="Insert before this surface number or comment.")
    mirror.add_argument("--turn", choices=("+y", "-y", "+x", "-x"), default="+y", help="Nominal local fold direction.")
    mirror.add_argument("--nominal-tilt-deg", type=float, default=45.0, help="Nominal mirror tilt (default: 45°).")
    mirror.add_argument("--angles-deg", type=_angle_list,
                        help="Galvo offsets or absolute fold tilts in mechanical degrees, e.g. --angles-deg=-2,0,2.")
    mirror.add_argument("--base-configuration", type=int, help="Inherit from this configuration (default: active).")
    mirror.add_argument("--gap-before-mm", type=float, help="Distance to the mirror (default: centred in the gap).")
    mirror.add_argument("--clear-radius-mm", type=float, help="Circular clear radius at the mirror.")
    mirror.add_argument("--name", help="Mirror comment to use in OpticStudio and in reports.")
    move = commands.add_parser("move-axial", help="Stage an axial move of a lens or a group of surfaces.")
    move.add_argument("--first", required=True, help="First moved surface number or comment.")
    move.add_argument("--last", required=True, help="Last moved surface number or comment.")
    move.add_argument("--offset-mm", required=True, type=float, help="Axial displacement in mm, positive along the beam.")

    align = commands.add_parser("align-group", help="Stage a tilt or decentre of an air-spaced group.")
    align.add_argument("--dx-mm", type=float, default=0.0, help="Decentre along local X in mm.")
    align.add_argument("--dy-mm", type=float, default=0.0, help="Decentre along local Y in mm.")
    for axis in "xyz":
        align.add_argument(f"--tilt-{axis}-deg", type=float, default=0.0, help=f"Tilt about local {axis.upper()} in degrees.")

    focus = commands.add_parser("refocus", help="Find a shared image-plane position for the open sequential lens.")
    focus.add_argument("--span-mm", type=float, default=1.0, help="Search this far on each side (default: 1 mm).")
    focus.add_argument("--steps", type=int, default=9, help="Odd number of sampled focus positions (default: 9).")
    focus.add_argument("--min-pass-fraction", type=float, default=0.0,
                       help="Minimum sampled pupil pass fraction per case, between 0 and 1.")
    focus.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "output" / "refocus",
                       help="Trial and before/after CSV folder (default: output/refocus).")
    for command in (mirror, move, align, focus):
        command.add_argument("--save-as", type=Path, help="New .zmx or .zos file for the staged copy.")
        confirmation = command.add_mutually_exclusive_group()
        confirmation.add_argument("--preview", action="store_true", help="Check and discard the staged edit.")
        confirmation.add_argument("--yes", action="store_true", help="Save the new file without an interactive prompt.")

    inspect = commands.add_parser("inspect", help="Snapshot a sequential lens and optionally export an alignment sheet.")
    inspect.add_argument("--output", type=Path, help="JSON snapshot (default: output/inspection/<lens>.json).")
    inspect.add_argument("--alignment-csv", type=Path, help="Write surface positions and axes to this CSV.")

    compare = commands.add_parser("compare", help="Compare two lens snapshots without OpticStudio.")
    compare.add_argument("before", type=Path, help="Baseline .json snapshot from inspect.")
    compare.add_argument("after", type=Path, help="Edited .json snapshot from inspect.")
    compare.add_argument("--output", type=Path, help="Optional JSON file of the changes.")

    diagnose = commands.add_parser("diagnose", help="Locate sequential ray clipping and export surface footprints.")
    diagnose.add_argument("--surface", help="Also measure the footprint at this surface number or comment.")
    diagnose.add_argument("--field", type=int, help="Field number (default: all fields).")
    diagnose.add_argument("--wave", type=int, help="Wavelength number (default: all wavelengths).")
    diagnose.add_argument("--mirror", help="Include the angles of this configured mirror, by number or comment.")
    diagnose.add_argument("--output-dir", type=Path, help="Report folder (default: output/diagnostics/<lens>).")
    diagnose.add_argument("--plot", action="store_true", help="Plot the worst sampled footprint (requires matplotlib).")
    for command in (inspect, diagnose):
        command.add_argument("lens", nargs="?", type=Path, help="Saved .zmx/.zos file (default: open OpticStudio lens).")
        configurations = command.add_mutually_exclusive_group()
        configurations.add_argument("--configuration", type=int, help="Configuration number (default: active).")
        configurations.add_argument("--all-configurations", action="store_true", help="Read every configuration.")

    scan = commands.add_parser("scan-optos", help="Trace the SLO pupil scan and write a CSV.")
    scan.add_argument("--csv", type=Path, default=PROJECT_ROOT / "output" / "optos_slo_scan.csv",
                      help="CSV destination (default: output/optos_slo_scan.csv).")
    optimise = commands.add_parser("optimise-optos", help="Tune the SLO's second relay lens.")
    optimise.add_argument("--span-mm", type=float, default=2.0, help="Search ± this distance (default: 2).")
    optimise.add_argument("--steps", type=int, default=9, help="Odd number of lens positions (default: 9).")
    for command in (scan, optimise):
        command.add_argument("--polygon-deg", type=_angle_list, default=DEFAULT_OPTOS_ANGLES,
                             help="Vertical polygon angles (default: -3,0,3).")
        command.add_argument("--galvo-deg", type=_angle_list, default=DEFAULT_OPTOS_ANGLES,
                             help="Horizontal galvo angles (default: -3,0,3).")

    fringes = commands.add_parser("fringes", help="Export the interferometer's offline fringe sweeps.")
    fringes.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "output" / "interferometer",
                         help="Destination for the CSV and figure (default: output/interferometer).")

    analyze = commands.add_parser("analyze", aliases=["analyse"], help="Measure sequential spot size and optical path.")
    analyze.add_argument("design", help="Design name, JSON recipe, or saved .zmx/.zos file.")
    analyze.add_argument("--from", dest="first", help="First path surface number or comment (default: 1).")
    analyze.add_argument("--to", dest="last", help="Last path surface number or comment (default: image).")
    analyze.add_argument("--field", type=int, help="Field number. The CSV defaults to all fields.")
    analyze.add_argument("--wave", type=int, help="Wavelength number. The CSV defaults to all wavelengths.")
    configurations = analyze.add_mutually_exclusive_group()
    configurations.add_argument("--configuration", type=int, help="Configuration number for a saved lens.")
    configurations.add_argument("--all-configurations", action="store_true",
                                help="Measure every native configuration in the lens.")
    analyze.add_argument("--mirror", help="Configured mirror surface number or comment to report its angles.")
    analyze.add_argument("--diffraction", action="store_true", help="Export native FFT MTF, PSF and wavefront data.")
    analyze.add_argument("--output-dir", type=Path, help="Report folder (default: output/analysis/<design>).")

    quality = commands.add_parser("image-quality", help="Measure MTF and PSF across fields, wavelengths and configurations.")
    quality.add_argument("lens", nargs="?", type=Path, help="Saved .zmx or .zos file (default: open OpticStudio lens).")
    quality.add_argument("--configuration", type=int, help="Configuration number to measure (default: all).")
    quality.add_argument("--field", type=int, help="Field number to measure (default: all).")
    quality.add_argument("--wave", type=int, help="Wavelength number to measure (default: all).")
    quality.add_argument("--sampling", type=int, choices=SAMPLINGS, default=64, help="FFT pupil grid width (default: 64).")
    quality.add_argument("--frequency", type=float, action="append",
                         help="Image-space frequency in lp/mm. Repeat to select several (default: 25, 50 and 100).")
    quality.add_argument("--mtf-target", type=_mtf_target, action="append", default=[],
                         help="Minimum MTF in both directions, for example --mtf-target 50=0.30. Repeat for more targets.")
    quality.add_argument("--max-r80-um", type=float, help="Maximum sampled 80%% PSF energy radius in µm.")
    quality.add_argument("--min-strehl", type=float, help="Minimum sampled Strehl ratio (0–1).")
    quality.add_argument("--pixel-pitch-um", type=float, help="Detector pixel pitch in µm. Adds its Nyquist frequency.")
    quality.add_argument("--min-nyquist-mtf", type=float, help="Minimum optical MTF at detector Nyquist (0–1).")
    quality.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "output" / "image_quality",
                         help="Report folder (default: output/image_quality).")
    quality.add_argument("--save-psf", action="store_true", help="Also save each native PSF grid as JSON.")
    quality.add_argument("--plot", action="store_true", help="Plot the case with the largest sampled R80 (requires matplotlib).")

    review = commands.add_parser("review-analysis", help="Compare ray reports and check optical limits offline.")
    review.add_argument("current", type=Path, help="Current ray measurement CSV from analyze, diagnose or refocus.")
    review.add_argument("--baseline", type=Path, help="Baseline ray measurement CSV for before/after comparison.")
    review.add_argument("--max-rms-um", type=float, help="Maximum geometric RMS spot radius per case in µm.")
    review.add_argument("--min-pass-fraction", type=float, help="Minimum geometric pupil pass fraction per case (0–1).")
    review.add_argument("--max-rms-increase-um", type=float, help="Maximum RMS radius increase from the baseline in µm.")
    review.add_argument("--max-opl-change-mm", type=float, help="Maximum absolute change in chief-ray OPL in mm.")
    review.add_argument("--output", type=Path, default=PROJECT_ROOT / "output" / "analysis_review.csv",
                        help="Pass/fail and differences CSV (default: output/analysis_review.csv).")

    alignment = commands.add_parser("sweep-alignment", help="Measure and rank alignment errors on a lens group.")
    alignment.add_argument("lens", nargs="?", type=Path, help="Saved .zmx or .zos file (default: open OpticStudio lens).")
    alignment.add_argument("--decenter-mm", type=float, default=0.05, help="Local X and Y half-span (default: 0.05 mm).")
    alignment.add_argument("--tilt-deg", type=float, default=0.1, help="Local X and Y tilt half-span (default: 0.1 degrees).")
    alignment.add_argument("--roll-deg", type=float, default=0.0, help="Local Z tilt half-span (default: off).")
    alignment.add_argument("--axial-mm", type=float, default=0.0, help="Axial movement half-span (default: off).")
    alignment.add_argument("--steps", type=int, default=3, help="Odd number of samples per axis (default: 3).")
    alignment.add_argument("--configuration", type=int, help="Configuration to measure (default: all).")
    alignment.add_argument("--field", type=int, help="Field number to measure (default: all).")
    alignment.add_argument("--wave", type=int, help="Wavelength number to measure (default: all).")
    alignment.add_argument("--max-rms-um", type=float, help="Maximum geometrical RMS spot radius per case in µm.")
    alignment.add_argument("--min-pass-fraction", type=float, help="Minimum sampled pupil pass fraction from 0 to 1.")
    alignment.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "output" / "alignment_sweep",
                           help="CSV destination (default: output/alignment_sweep).")
    alignment.add_argument("--plan", action="store_true", help="Print the trial offsets without OpticStudio.")
    for command in (align, alignment):
        command.add_argument("--first", required=True, help="First group surface number or comment.")
        command.add_argument("--last", required=True, help="Last group surface number or comment.")
        command.add_argument("--pivot-z-mm", type=float, default=0.0,
                             help="Pivot offset in the first surface's local Z (default: 0 mm at the vertex).")

    sweep = commands.add_parser("sweep-relay", help="Rank the 4f relay's alignment sensitivities.")
    sweep.add_argument("--spacing-mm", type=float, default=DEFAULT_SPANS["spacing"],
                       help="Lens 2 axial span (default: ±%(default)g mm).")
    sweep.add_argument("--defocus-mm", type=float, default=DEFAULT_SPANS["defocus"],
                       help="Image plane span (default: ±%(default)g mm).")
    sweep.add_argument("--decenter-mm", type=float, default=DEFAULT_SPANS["decenter"],
                       help="Lens 2 Y span (default: ±%(default)g mm).")
    sweep.add_argument("--tilt-deg", type=float, default=DEFAULT_SPANS["tilt"],
                       help="Lens 2 X tilt span (default: ±%(default)g degrees).")
    sweep.add_argument("--steps", type=int, default=3, help="Odd number of samples per perturbation (default: 3).")
    sweep.add_argument("--plan", action="store_true", help="Print the sweep cases offline.")
    sweep.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "output" / "relay_sensitivity",
                       help="Report folder (default: output/relay_sensitivity).")
    for command in (analyze, sweep, diagnose, focus, alignment):
        command.add_argument("--pupil-grid", type=int, default=11, help="Odd pupil grid width (default: 11).")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    try:
        if args.command == "list":
            for name, path in _examples().items():
                mode = "non-sequential" if path in NONSEQUENTIAL_PATHS else "sequential"
                print(f"{name:<18} {mode}")
            return 0

        if args.command == "doctor":
            with ZemaxSession(args.mode) as session:
                for key, value in session.info().items():
                    print(f"{key:>15}: {value}")
            return 0

        if args.command == "add-mirror":
            return _add_mirror(args)

        if args.command == "move-axial":
            from system_design.motion import move_axial

            return move_axial(args.first, args.last, args.offset_mm, ask_first=not args.yes,
                              save_as=args.save_as, preview_only=args.preview, debug=args.debug)

        if args.command == "align-group":
            from system_design.alignment import Alignment, align_group

            alignment = Alignment(dx_mm=args.dx_mm, dy_mm=args.dy_mm, tilt_x_deg=args.tilt_x_deg,
                                  tilt_y_deg=args.tilt_y_deg, tilt_z_deg=args.tilt_z_deg, pivot_z_mm=args.pivot_z_mm)
            return align_group(args.first, args.last, alignment, ask_first=not args.yes,
                               save_as=args.save_as, preview_only=args.preview, debug=args.debug)

        if args.command == "refocus":
            from system_design.focus import refocus

            return refocus(span_mm=args.span_mm, steps=args.steps, samples_across=args.pupil_grid,
                           min_pass_fraction=args.min_pass_fraction, output=args.output_dir,
                           ask_first=not args.yes, save_as=args.save_as, preview_only=args.preview, debug=args.debug)

        if args.command == "inspect":
            return _inspect(args)

        if args.command == "compare":
            return _compare(args)

        if args.command == "diagnose":
            return _diagnose(args)

        if args.command == "scan-optos":
            from my_designs.optos_slo.scan import run_scan

            return run_scan(args.polygon_deg, args.galvo_deg, args.csv)

        if args.command == "optimise-optos":
            from my_designs.optos_slo.scan import optimise

            return optimise(args.polygon_deg, args.galvo_deg, span_mm=args.span_mm, steps=args.steps)

        if args.command == "fringes":
            from my_designs.interferometer.fringes import export

            return export(args.output_dir)

        if args.command in ("analyze", "analyse"):
            return _analyze(args)

        if args.command == "image-quality":
            from system_design.image_quality import DEFAULT_FREQUENCIES, image_quality

            return image_quality(lens=args.lens, configuration=args.configuration, field=args.field, wave=args.wave,
                                 sampling=args.sampling, frequencies=args.frequency or DEFAULT_FREQUENCIES,
                                 mtf_targets=args.mtf_target, max_r80_um=args.max_r80_um, min_strehl=args.min_strehl,
                                 pixel_pitch_um=args.pixel_pitch_um, min_nyquist_mtf=args.min_nyquist_mtf,
                                 output=args.output_dir, save_psf=args.save_psf, plot=args.plot, debug=args.debug)

        if args.command == "review-analysis":
            from system_design.review import AnalysisLimits, review_analysis

            limits = AnalysisLimits(max_rms_um=args.max_rms_um, min_pass_fraction=args.min_pass_fraction,
                                    max_rms_increase_um=args.max_rms_increase_um,
                                    max_opl_change_mm=args.max_opl_change_mm)
            return review_analysis(args.current, args.output, baseline=args.baseline, limits=limits)

        if args.command == "sweep-alignment":
            from system_design.alignment_sweep import sweep_alignment

            return sweep_alignment(args.first, args.last, lens=args.lens, decenter_mm=args.decenter_mm,
                                   tilt_deg=args.tilt_deg, axial_mm=args.axial_mm, roll_deg=args.roll_deg,
                                   pivot_z_mm=args.pivot_z_mm, steps=args.steps, samples_across=args.pupil_grid,
                                   configuration=args.configuration, field=args.field, wave=args.wave,
                                   max_rms_um=args.max_rms_um, min_pass_fraction=args.min_pass_fraction,
                                   output=args.output_dir, plan_only=args.plan, debug=args.debug)

        if args.command == "sweep-relay":
            from my_designs._relay_sensitivity import sweep

            spans = dict(spacing=args.spacing_mm, defocus=args.defocus_mm, decenter=args.decenter_mm,
                         tilt=args.tilt_deg)
            return sweep(args.output_dir, spans, steps=args.steps, samples_across=args.pupil_grid,
                         plan_only=args.plan)

        if args.command == "build":
            return _check_or_build(_design_path(args.design), args)

        if args.design:
            path = _design_path(args.design)
            paths = {args.design: path}
        else:
            if args.angle_deg is not None or args.angles_deg is not None:
                raise ValueError("Select polygon_scanner when specifying its angles.")
            paths = _examples()
        failures = 0
        for name, path in paths.items():
            print(f"Checking {name}", flush=True)
            try:
                _check_or_build(path, args)
            except Exception as exc:
                if args.debug:
                    raise
                failures += 1
                print(f"Error in {name}: {exc}", file=sys.stderr)
        if not failures:
            print("Offline validation passed.")
        return int(failures > 0)
    except Exception as exc:
        if args.debug:
            raise
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
