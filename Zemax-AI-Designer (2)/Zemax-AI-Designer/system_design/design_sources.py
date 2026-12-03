"""Find example prescriptions and load Python or JSON designs."""

from __future__ import annotations

import runpy
from pathlib import Path

from system_design.design import PROJECT_ROOT, Design

DESIGNS_DIR = PROJECT_ROOT / "my_designs"
POLYGON_PATH = DESIGNS_DIR / "polygon_scanner.py"
INTERFEROMETER_PATH = DESIGNS_DIR / "interferometer" / "design.py"
NONSEQUENTIAL_PATHS = (POLYGON_PATH, INTERFEROMETER_PATH)


def examples() -> dict[str, Path]:
    examples = {path.stem: path for path in DESIGNS_DIR.iterdir()
                if path.suffix in (".py", ".json") and not path.name.startswith("_")}
    examples.update({path.parent.name: path for path in DESIGNS_DIR.glob("*/design.py")
                     if not path.parent.name.startswith("_")})
    return dict(sorted(examples.items(), key=lambda item: item[0].casefold()))


def design_path(selection: str) -> Path:
    path = Path(selection).expanduser()
    if path.suffix.lower() in (".py", ".json") and path.is_file():
        return path.resolve()
    if len(path.parts) == 1:
        name = path.stem if path.suffix.lower() in (".py", ".json") else path.name
        for label, example in examples().items():
            if label.casefold() == name.casefold():
                return example
    raise ValueError(f"Cannot find design {selection!r}. Run python -m system_design list "
                     "or pass a Python design or JSON recipe path.")


def load_design(path: Path) -> Design:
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
