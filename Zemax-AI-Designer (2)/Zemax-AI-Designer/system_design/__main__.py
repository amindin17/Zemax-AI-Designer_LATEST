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
from system_design.session import VALID_MODES, ZemaxSession

DESIGNS_DIR = PROJECT_ROOT / "my_designs"
POLYGON_PATH = DESIGNS_DIR / "polygon_scanner.py"
INTERFEROMETER_PATH = DESIGNS_DIR / "interferometer" / "design.py"
DEFAULT_OPTOS_ANGLES = (-3.0, 0.0, 3.0)


def _examples() -> dict[str, Path]:
    # Small designs are single files. Designs with companion analyses get a folder.
    examples = {path.stem: path for path in DESIGNS_DIR.glob("*.py")
                if not path.name.startswith("_")}
    examples.update({path.parent.name: path for path in DESIGNS_DIR.glob("*/design.py")
                     if not path.parent.name.startswith("_")})
    return dict(sorted(examples.items(), key=lambda item: item[0].casefold()))


def _design_path(selection: str) -> Path:
    path = Path(selection).expanduser()
    if path.suffix.lower() == ".py" and path.is_file():
        return path.resolve()
    if len(path.parts) == 1:
        name = path.stem if path.suffix.lower() == ".py" else path.name
        for label, example in _examples().items():
            if label.casefold() == name.casefold():
                return example
    raise ValueError(f"Cannot find design {selection!r}. Run python -m system_design list "
                     "or pass the path to a .py design file.")


def _load_design(path: Path) -> Design:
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m system_design",
        description="Build sequential and non-sequential designs in OpticStudio.",
    )
    parser.add_argument("--debug", action="store_true", help="Show Python tracebacks.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List the example designs.")
    check = commands.add_parser("check", help="Preview and validate designs without OpticStudio.")
    check.add_argument("design", nargs="?", help="Example name or .py path. Omit to check all examples.")
    build = commands.add_parser("build", help="Build a model and open it in OpticStudio.")
    build.add_argument("design", help="Example name or .py path.")
    build.add_argument("--save-as", type=Path, help="Override the design's .zmx or .zos output path.")
    doctor = commands.add_parser("doctor", help="Test the OpticStudio connection without editing the model.")
    for command in (build, doctor):
        command.add_argument("--mode", choices=VALID_MODES, default="extension",
                             help="Use the open GUI (default) or launch a separate instance.")
    for command in (check, build):
        angles = command.add_mutually_exclusive_group()
        angles.add_argument("--angle-deg", type=float, help="Use one mechanical polygon angle.")
        angles.add_argument("--angles-deg", type=_angle_list, help="Use several polygon angles, e.g. 0,-2,2.")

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

    return parser
    return parser



def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    try:
        if args.command == "list":
            for name, path in _examples().items():
                mode = "non-sequential" if path in (POLYGON_PATH, INTERFEROMETER_PATH) else "sequential"
                print(f"{name:<18} {mode}")
            return 0

        if args.command == "doctor":
            with ZemaxSession(args.mode) as session:
                for key, value in session.info().items():
                    print(f"{key:>15}: {value}")
            return 0

        if args.command == "scan-optos":
            from my_designs.optos_slo.scan import run_scan

            return run_scan(args.polygon_deg, args.galvo_deg, args.csv)

        if args.command == "optimise-optos":
            from my_designs.optos_slo.scan import optimise

            return optimise(args.polygon_deg, args.galvo_deg, span_mm=args.span_mm, steps=args.steps)

        if args.command == "fringes":
            from my_designs.interferometer.fringes import export

            return export(args.output_dir)

        if args.command == "build":
            return _check_or_build(_design_path(args.design), args)

            return export(args.output_dir)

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
