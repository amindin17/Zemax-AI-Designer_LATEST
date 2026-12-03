# Zemax AI Designer

Define an optical system in Python, check its geometry offline, and build it in
Ansys Zemax OpticStudio. Start with the singlet, then copy it to make your own
design, or edit a staged copy of an open lens. The same commands run from PyCharm's terminal or PowerShell.

## Get started

Open a terminal in the folder containing this README. Python 3.10 or later
can list and check the examples without installing packages or opening OpticStudio.

```powershell
python -m system_design list
python -m system_design check
```

For live builds, use Windows with OpticStudio and a licence that supports the
ZOS-API. Use your project interpreter if it already has ZOSPy. Otherwise, set up
a Python 3.13 environment.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Save your work in OpticStudio, open a fresh sequential system and enable
**Programming → Interactive Extension**. Check the connection and build the
singlet.

```powershell
.\.venv\Scripts\python.exe -m system_design doctor
.\.venv\Scripts\python.exe -m system_design build singlet
```

Look for the 3D layout in the GUI and `output/singlet.zmx` on disk. The examples
below use `python` for your project interpreter. Use the full `.exe` path above
if your environment is inactive.

`build` replaces the open OpticStudio system after checking for unsaved changes.
Use `--mode standalone` to build in a separate instance and open the saved
lens afterwards. For sequential builds in the GUI, start in sequential mode.
Change the destination with `--save-as output/my_run.zmx` to keep earlier runs.
Use `python -m system_design --help` for all commands.

## Example designs

Run `python -m system_design check DESIGN` for a preview, then
`python -m system_design build DESIGN` for the native model.

| Design | Mode | What it demonstrates | Guide |
|---|---|---|---|
| `singlet` | Sequential | Three fields and wavelengths through a single N-BK7 lens | [GUI exercises](docs/learn_zemax_opticstudio.pdf) |
| `relay_4f` | Sequential | A 1× inverted image with two 40 mm N-BK7 lenses and a marked Fourier plane | [Python design](my_designs/relay_4f.py) |
| `achromatic_relay` | Sequential | A 1× broadband relay using two cemented doublets | [Python design](my_designs/achromatic_relay.py) |
| `broadband_singlet_relay` | Sequential | A JSON recipe for the singlet comparison at the same three wavelengths | [JSON recipe](my_designs/broadband_singlet_relay.json) |
| `optos_slo` | Sequential | Two scanners, a 4f relay and an ellipsoidal mirror conjugating the galvo and eye pupil | [SLO geometry and pupil scan](docs/optos_slo.md) |
| `polygon_scanner` | Non-sequential | Whole-wheel rotation, a slit, a 4f relay, a 2× objective and detector flux | [Polygon configurations](docs/polygon_nsc.md) |
| `interferometer` | Non-sequential | A Michelson with a coherent camera and angle, Z and thickness sweeps at 850 and 1300 nm | [Interferometer and fringes](docs/interferometer.md) |

```powershell
python -m system_design build relay_4f
python -m system_design build polygon_scanner --angles-deg=0,-2,2
python -m system_design scan-optos
python -m system_design optimise-optos
python -m system_design fringes
```

The 4f example saves `output/relay_4f.zmx` and reports chief rays at the
Fourier and image planes. Edit the two focal lengths at the top of the
design file to change the paraxial magnification, which is −f₂/f₁.

The polygon command creates three native configurations. The SLO scan and
relay optimiser use standalone OpticStudio and write their results to
`output/`. The fringe export runs offline and writes a CSV. Install
`matplotlib` in your project interpreter to generate the fringe figure too.

## Edit, measure and compare

Run `my_interrupt.py` with Interactive Extension enabled to insert parts
into a staged copy of the open lens. Review the changes and save the result
under a new filename. Use `add-mirror` to create galvo scan poses or alternate
fold layouts in the native Multiple Configuration Editor. Use
`analyze --all-configurations` to trace the poses in a saved sequential lens.

| I want to… | Command |
|---|---|
| Show a colleague or AI what I edited in the Lens Data Editor | `inspect` before and after, then `compare` |
| Find the aperture clipping a scan pose | `diagnose --all-configurations` |
| Shift a lens and hold the detector plane in place | `move-axial` |
| Export surface positions and orientations for alignment | `inspect --alignment-csv` |
| Tilt or decentre a group using native coordinate breaks | `align-group` |
| Find which alignment error affects the design most | Run `my_alignment.py` in PyCharm, or use `sweep-alignment` |
| Tune the image plane of the lens open in OpticStudio | Run `my_focus.py` in PyCharm, or use `refocus` |
| Check spot size and ray coverage targets, or compare two analyses | `review-analysis` |
| Check MTF at camera frequencies and measure the diffraction spot | Run `my_image_quality.py` in PyCharm, or use `image-quality` |
| Build a design and check a reusable set of requirements in one run | `verify` with a [verification job](docs/relay_4f_verification.json) |

```powershell
python -m system_design analyze singlet --field 1 --wave 2
python -m system_design analyze achromatic_relay --diffraction
python -m system_design sweep-relay --plan
python -m system_design sweep-relay
python -m system_design check my_designs/broadband_singlet_relay.json
```

For output formats, Windows checks, and the JSON recipe format, see the
[workflow guide](docs/workflows.md).

## Open a saved reference model

The `reference_models/` folder holds the uploaded Optos SLO, polygon scanner
and 4f relay prescriptions. Open them directly in OpticStudio to inspect
the saved layout. New builds and reports go to `output/`.

## Develop a design

1. Copy `my_designs/singlet.py` to `my_designs/my_design.py`.
2. Give the design a new title and output path. Edit `design = Design(...)`
   with your aperture, fields, wavelengths and surfaces. Use millimetres for
   dimensions, degrees for angles and micrometres for wavelengths.
3. List surfaces in encounter order. A surface's thickness is the distance to
   the next surface. For `lens()`, `air_after` is measured from the back of
   the glass. The builder adds the final image surface.
4. Run `python -m system_design check my_design`, then
   `python -m system_design build my_design`. Confirm the named surfaces and
   ray checkpoints in OpticStudio.

An example with its own analysis can use `my_designs/<name>/design.py` and a
companion module in the same folder. The CLI also accepts a path to a trusted
sequential Python file. Keep the prescription importable by putting live
calls in functions or inside the `if __name__ == "__main__"` block.

For a new non-sequential design, follow `make_components()` and `build()` in
`my_designs/polygon_scanner.py`. Define named components in light-path order,
then use the object numbers returned by `write_components()` to set up scans
and detectors. Register its build and preview in `system_design/__main__.py`
to expose it through the CLI.

| Change | Where it goes |
|---|---|
| Optical layout and inputs | `my_designs/` |
| Design-specific sweeps, fitting and reports | Next to that design, as in `my_designs/optos_slo/scan.py` |
| Reusable optics and their surface definitions | `system_design/optics.py` and `system_design/surfaces.py` |
| Prescription and recipe validation | `system_design/design.py` and `system_design/recipes.py` |
| Sequential build API and Lens Data Editor writes | `system_design/lens_builder.py` |
| Non-sequential objects and editor writes | `system_design/nsc.py` |
| Ray tracing and image-quality reporting | `system_design/analysis.py` and `system_design/report.py` |
| Aperture, fields and wavelengths | `system_design/settings.py` |
| OpticStudio connection and file operations | `system_design/session.py` |

Run the offline checks after editing shared code.

```powershell
python -m system_design check
python -m unittest discover -s tests
```

For a worked design edit and reusable component, see the
[two-page developer manual](docs/zemax_user_manual.pdf).
