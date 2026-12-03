# Edit, measure and compare optical systems

Run the commands from the project folder containing `system_design/`.
The JSON check and sweep preview run with Python alone. OpticStudio and
ZOSPy on Windows provide the live edits, ray traces and diffraction data.

## Insert an optic into an open lens

1. Open a sequential lens in millimetres and enable **Programming → Interactive Extension**.
2. Edit the `EDITS` list in `my_interrupt.py`. For a relay with a **Fourier plane** comment,
   try `place(fold_mirror(turn="+y"), before="Fourier plane")`.
3. Run `python my_interrupt.py`. Review the proposed gap, changed radii and new surface rows.
   Type `y` to save the edited lens. Open the printed destination in OpticStudio.

Set `PREVIEW_ONLY = True` for a preview you can discard. Each run opens a
secondary copy of the connected system for planning and writing. A cancelled
edit or failed placement closes that copy. The existing system stays open.
By default, completed edits use a unique filename in `output/edits/`. Use
`SAVE_AS` to choose a new path. The file must have a new name.

For folds, check the downstream coordinate breaks in the 3D layout.
`gap_before` is the physical distance from the previous surface to the new
optic. Omit it to centre the optic within the available gap. Use OpticStudio’s
**Lens Catalogs** to browse and insert a stock lens by hand.
[OpticStudio system copy API](https://developer.synopsys.com/docs/zos-api-interface-2025-r1/interface_z_o_s_a_p_i_1_1_i_optical_system.xhtml)

## Add a galvo and trace its configurations

Open `reference_models/relay_4f.zmx` in OpticStudio and enable
**Programming → Interactive Extension**. From the project terminal run the
following commands. Review the preview and enter `y` to save the staged lens.

```powershell
python -m system_design add-mirror galvo --before "Fourier plane" --angles-deg=-2,0,2 --save-as output/relay_galvo.zmx
python -m system_design analyze output/relay_galvo.zmx --all-configurations --mirror "scan mirror"
```

For a single starting configuration, the new lens has configuration 1 at
0°, configuration 2 at −2°, and configuration 3 at +2° mechanical about
the nominal 90° fold. Open the saved lens and inspect the **Multiple
Configuration Editor**. A `PRAM` row drives the entry tilt. A surface
pickup drives the exit tilt, so the mirror steers the beam while the
downstream frame keeps its nominal orientation. The reflected beam changes
by −4° and +4° in those two poses, before any downstream optics.
[OpticStudio scanning mirror model](https://optics.ansys.com/hc/en-us/articles/42661771974931-How-to-model-a-scanning-mirror)

The report writes `output/analysis/relay_galvo/spot_and_path.csv`. For each
configuration, field and wavelength it gives the mechanical and optical
scan angle, chief-ray position at the selected end plane, RMS spot size at
the image, and the first surface that vignetted any sampled ray. For a pupil
measurement, use `--to "name of pupil plane"`. Use physical clear apertures
in the lens model when evaluating clipping.

The same edit can run from `my_interrupt.py`. In `EDITS`, use
`place(scan_mirror(turn="+y"), before="Fourier plane", mechanical_angles_deg=[-2, 0, 2])`.
Use `BASE_CONFIGURATION` in the script or `--base-configuration` on the
command line to select the configuration whose values each new pose inherits.
The default is the active configuration. Extra poses vary one inserted
mirror at a time, and a requested nominal angle uses the base pose.

## Compare alternate fold layouts

```powershell
python -m system_design add-mirror fold --before "Fourier plane" --angles-deg=40,45,50 --save-as output/relay_folds.zmx
```

Start from the original sequential relay. Fold angles are mechanical tilts
in the selected nominal fold direction. Here both coordinate breaks follow
the mirror tilt, so the downstream arm rotates with the fold. The preview
shows the image vertex for each pose in OpticStudio's global coordinates.
Add `--preview` for a preview you can discard.

If a pre-existing configuration operand controls a spacing or curvature
the insertion needs to rewrite, the preview identifies that conflict.
Choose an insertion point that uses a different gap, or make the edit in
a model with geometry you can change.

## Compare a manual edit

Open `reference_models/relay_4f.zmx` and enable **Programming → Interactive
Extension**. Capture a baseline, then make an edit in OpticStudio, such as
changing the front radius of lens 2. Enable Interactive Extension again
and run the second `inspect` command. A saved `.zmx` or `.zos` path after
`inspect` is also accepted.

```powershell
python -m system_design inspect --output output/before.json
python -m system_design inspect --output output/after.json --alignment-csv output/alignment.csv
python -m system_design compare output/before.json output/after.json --output output/changes.json
```

`inspect` captures the current state, including unsaved GUI edits. The
snapshot records surfaces, spacing, glass, apertures, fields, wavelengths,
and coordinate transforms. Lengths in the surface table are in mm.
`compare` runs offline and reports changed values, added surfaces and removed
surfaces. It can match surfaces by saved labels within the same file and by
unique comments across files. Give key surfaces unique comments, especially
before saving the lens under a new filename.

Use the same configuration selection in both snapshots. Add
`--all-configurations` to include every pose, or use `--configuration 2`
for a specific pose. The alignment CSV gives each surface vertex in global
XYZ, the local Z axis and local X direction for clocking, and the clear and
mechanical semi-diameters. Reference those coordinates to the
OpticStudio global reference surface listed in the CSV.

## Find what clips a scan

```powershell
python -m system_design diagnose output/relay_galvo.zmx --all-configurations --mirror "scan mirror"
```

The command also works on an open sequential lens with Interactive Extension
enabled when you omit the filename. The default report folder is
`output/diagnostics/relay_galvo/` for the example above.

| Report | What to look for |
|---|---|
| `ray_summary.csv` | Pass fraction and separate counts of vignetted rays and trace failures for each configuration, field and wavelength |
| `clipping_surfaces.csv` | Counts grouped by the first surface that clips a ray, with aperture shape, size and decentre where available |
| `footprints.csv` | Sample coordinates in the surface's local frame, with blank positions for rays without an intercept there |

Use `--surface "Fourier plane"` to include a footprint at a named plane even
when it has no assigned clipping. Use `--pupil-grid 21` for finer sampling and
`--plot` with Matplotlib installed for a PNG of the worst case. The dashed line
shows the native aperture outline or the clear semi-diameter. The pass
fraction describes equal-weight geometric ray samples through the lens's
configured pupil. Compare individual scan poses using the same sampling and
aperture settings.

## Shift a lens along the beam

Open a fresh copy of `reference_models/relay_4f.zmx` and enable Interactive
Extension. This moves both surfaces of lens 2 by 0.1 mm towards the image.

```powershell
python -m system_design move-axial --first "lens 2 (f=40) front" --last "lens 2 (f=40) back" --offset-mm 0.1 --preview
python -m system_design move-axial --first "lens 2 (f=40) front" --last "lens 2 (f=40) back" --offset-mm 0.1 --save-as output/relay_shifted.zmx
```

Use a negative offset to move upstream. Select a contiguous, straight group
with an editable air gap at each end. The command lengthens one gap and
shortens the other, then checks the motion and image plane in every
configuration. If a solve defines either gap, the preview identifies the
conflict. To save the verified copy, review the two gap changes and enter
`y` at the prompt. Open the new lens in OpticStudio to compare it with
the baseline.

From Python, use `system_design.motion.move_axial()` for the same staged
edit. `system_design.inspection` provides `capture_snapshot()` and
`compare_snapshots()`, and `system_design.diagnostics` provides
`export_diagnostics()` for an existing Zemax session.

## Tilt or decentre a lens group

Open `reference_models/relay_4f.zmx` in OpticStudio and enable
**Programming → Interactive Extension**. Use the surface comments or numbers
to select an air-spaced group. This example decentres lens 2 in local Y and
tilts it about local X.

```powershell
python -m system_design align-group --first "lens 2 (f=40) front" --last "lens 2 (f=40) back" --dy-mm 0.05 --tilt-x-deg 0.1 --preview
```

OpticStudio adds the coordinate breaks around the group. The command checks
the group's internal geometry and the surrounding optics in each
configuration. The pivot defaults to the first surface vertex. Use
`--pivot-z-mm 2.5` to move it 2.5 mm along that surface's local Z. Replace
`--preview` with `--save-as output/aligned.zmx` and approve the prompt to
write a separate lens file.
[OpticStudio Tilt/Decenter Elements](https://ansyshelp.ansys.com/public/Views/Secured/Zemax/v252/en/OpticStudio_User_Guide/OpticStudio_Help/topics/Tilt_Decenter_Elements.html)

## Rank alignment errors

1. Open `reference_models/relay_4f.zmx` and enable Interactive Extension.
2. Run `my_alignment.py` in PyCharm. It tests lens 2 at nominal, then sweeps
   local X and Y decentre, X and Y tilt, and axial spacing one at a time.
   Update `FIRST_SURFACE` and `LAST_SURFACE` to test your own lens group.
3. Open `output/alignment_sweep/alignment_ranking.csv`. The ranking prioritises
   failed measurements and pupil loss, then the largest increase in RMS spot
   radius. `alignment_trials.csv` gives each offset's worst case.
   `alignment_sweep.csv` includes spot, pupil pass fraction and centroid shift
   for every measured configuration, field and wavelength.

Each trial uses its own copy of the starting model. Use physical clear
apertures when evaluating clipping. Set `MAX_RMS_UM` or `MIN_PASS_FRACTION`
in the runner to see the largest tested symmetric span that meets those
limits for every measured case. The span applies to the sampled positions
and to one axis at a time. Use `RUN_SWEEP = False` in the same runner to
preview a single tilt and decentre.

The equivalent terminal command accepts an open lens or a saved lens filename
after `sweep-alignment`. Add `--plan` to see the offsets offline, or use
`--configuration`, `--field` and `--wave` to limit the ray measurements.

```powershell
python -m system_design sweep-alignment --first "lens 2 (f=40) front" --last "lens 2 (f=40) back" --axial-mm 0.1
```

## Refocus an open lens

1. Open `reference_models/relay_4f.zmx` in OpticStudio and save a working
   copy. To give the search a defocused starting point, add **0.5 mm** to
   the **Thickness** of the surface commented **lens 2 (f=40) back**.
2. Enable **Programming → Interactive Extension** and run `my_focus.py` in
   PyCharm. It previews a search over ±1 mm in nine steps.
3. Open `output/refocus/focus_trials.csv`. The selected row shows the shift
   along the beam and the worst RMS spot radius. Open `focus_before.csv`
   and `focus_after.csv` in that folder to see each field, wavelength and
   configuration.
4. To save the selected focus, set `PREVIEW_ONLY = False` in `my_focus.py`.
   Enable Interactive Extension again, rerun the file, and enter `y` to
   save `output/refocused.zmx`. Open that copy in OpticStudio. Set
   `SAVE_AS` to a new filename for later runs.

The tool adjusts the shared thickness immediately before the image plane.
It ranks positions by the largest geometric RMS spot radius across all
fields, wavelengths and configurations. Every normalized pupil sample
that reached the image at baseline must also reach it at the selected
position. If the baseline already has the best sampled focus, the preview
reports a zero shift. An afocal lens or an image-space gap driven by a solve
or configuration operand needs a different focus workflow.

Use `SPAN_MM`, `STEPS` and `PUPIL_GRID` at the top of `my_focus.py` to change
the search. The same tool runs from the project terminal.

```powershell
python -m system_design refocus --span-mm 1 --steps 9 --preview
```

## Compare results against optical requirements

```powershell
python -m system_design review-analysis output/refocus/focus_after.csv --baseline output/refocus/focus_before.csv
```

`review-analysis` runs offline. It pairs cases by configuration, field and
wavelength, checks their field coordinates and pupil sampling, and writes
`output/analysis_review.csv` with before/after values and pass or fail
reasons. A missing case or incompatible field, wavelength, pupil grid
or recorded mirror pose is flagged in the CSV. A worst-case improvement
can still leave an individual field worse, so the report includes every
matched case.

Use ray CSVs from `analyze`, `diagnose` or `refocus`. Set your optical limits
with `--max-rms-um` and `--min-pass-fraction`. With a baseline, you can use
`--max-rms-increase-um` to limit per-case spot degradation. For two
`analyze` reports with matching path endpoints, `--max-opl-change-mm`
limits the absolute chief-ray OPL change. A failed review exits with
code 1 and still writes the case-by-case CSV.

## Check the spot and optical path

```powershell
python -m system_design analyze singlet --field 1 --wave 2
python -m system_design analyze relay_4f --from "Fourier plane" --to image
python -m system_design analyze reference_models/relay_4f.zmx --diffraction
```

`analyze` builds the named prescription or opens the saved file in a standalone
OpticStudio session. It writes `output/analysis/<design>/spot_and_path.csv`.
Use `--output-dir` to keep multiple runs of the same design.

- **Spot** is the RMS radius in µm about the centroid of the valid geometric rays
  at the image. The report gives separate counts for vignetted and failed rays.
  The pupil pass fraction counts equal-weight samples through a circular grid.
- **Geometric path** is the sum of straight segment lengths along the chief ray.
  Use it for ordinary sequential systems with homogeneous media.
- **Optical path length** is the difference between OpticStudio's native
  `OPTH` values at the selected surfaces. It includes material index and
  phase surfaces. Both lengths are in mm. By default, the first surface and
  image bound the path so the infinite object distance is outside the sum.
  A failed or vignetted chief ray leaves both path cells blank.
  [OpticStudio ray operands](https://ansyshelp.ansys.com/public/Views/Secured/Zemax/v252/en/OpticStudio_User_Guide/OpticStudio_Help/topics/Constraints_on_Real_Ray_Data.html)

For an on-axis check, the supplied singlet at 0.5876 µm has **50 mm**
geometric path and about **52.584 mm** OPL from its front surface to its
image. The chief ray travels 5 mm in N-BK7 and 45 mm in air.

`--diffraction` also exports native FFT MTF, FFT PSF and wavefront grids as
JSON with settings. Use `--field` and `--wave` to match the GUI settings. The
default diffraction export uses field 1 and the primary wavelength.
The CSV defaults to every field and wavelength in the active configuration.
Use `--configuration` to choose one or `--all-configurations` for the entire
lens. With `--diffraction --all-configurations`, the diffraction exports go
into a separate folder for each configuration.

For the Michelson, run `python -m system_design fringes`. The offline CSV
contains the modelled OPL of the three returns at the camera centre and the
two sample-minus-reference differences. `interferometer_configurations.csv`
reports the predicted beam overlap and OPD in the same order as the native
OpticStudio configurations.

## Check MTF and PSF against image requirements

1. Open `reference_models/relay_4f.zmx` in OpticStudio and enable
   **Programming → Interactive Extension**. Use focal image space and set
   **MTF Units** to cycles per millimetre in the System Explorer.
2. Run `my_image_quality.py` in PyCharm. It runs native FFT MTF and FFT PSF
   for each configuration, field and wavelength. Set `CONFIGURATION`,
   `FIELD` or `WAVELENGTH` at the top of the script to narrow the run.
3. Open `output/image_quality/image_quality.csv` for MTF50, sampled Strehl,
   PSF R50 and R80, and the reason for any failure. `mtf_samples.csv` gives
   tangential and sagittal contrast at each requested frequency.
   `mtf_curves.csv` contains the original sampled curves.

Set `MTF_TARGETS` to frequency and minimum-contrast pairs and the report
checks the lower of the tangential and sagittal values at each frequency.
An out-of-range target is marked unavailable and fails that case. Set
`PIXEL_PITCH_UM` to add the detector's Nyquist frequency, equal to
500 divided by pixel pitch in µm. Set `MIN_NYQUIST_MTF` to check optical
MTF at that frequency.

```powershell
python -m system_design image-quality --mtf-target 50=0.30 --pixel-pitch-um 5 --min-nyquist-mtf 0.15
```

Omit the lens filename to use the lens open in OpticStudio. Pass a saved
`.zmx` or `.zos` filename after `image-quality` to run it in a standalone
session. Use `--output-dir` to keep reports from different designs.

R50 and R80 are the radii containing 50% and 80% of the sampled PSF
energy about its intensity centroid. The report includes pixel spacing,
grid width and the fraction of sampled energy at the border. An R80
limit requires the measured circle to fit inside the grid. The sampled
Strehl ratio is the largest native intensity value relative to the
unaberrated PSF peak. Increase `SAMPLING` to check that the results
converge. FFT PSF uses a plane perpendicular to the chief ray.
[OpticStudio FFT MTF](https://ansyshelp.ansys.com/public/Views/Secured/Zemax/v252/en/OpticStudio_User_Guide/OpticStudio_Help/topics/FFT_MTF.html) · [OpticStudio FFT PSF](https://ansyshelp.ansys.com/public/Views/Secured/Zemax/v252/en/OpticStudio_User_Guide/OpticStudio_Help/topics/FFT_PSF.html)

Set `SAVE_PSF_GRIDS = True` to export the native JSON grids. Set `PLOT = True`
with Matplotlib installed for a PNG showing the MTF and PSF of the case
with the largest sampled R80. A failed measurement or optical check exits
with code 1 and still writes the reports.

## Run a repeatable verification job

Open the project folder in PyCharm. The sample `docs/relay_4f_verification.json`
specifies the 4f design, the Fourier-plane-to-image path, minimum test
coverage and example spot, path and MTF limits. Check the file offline,
then build and measure it in standalone OpticStudio.

```powershell
python -m system_design verify docs/relay_4f_verification.json --check
python -m system_design verify docs/relay_4f_verification.json --output-dir output/relay_verified
```

Start with `output/relay_verified/verification.json`. It records the verdict,
the requirements, the number of measured cases and the reasons for failed
checks. The same folder contains the saved lens, a ray review and detailed
MTF and PSF measurements when requested. A portable `recheck.json` refers to
the saved model beside it, so a colleague can rerun the checks from the same
folder. Each run writes to a new folder. Omit `--output-dir` to have the tool
create one under `output/verification/` and print its path.

To check a manual edit, open the saved model in OpticStudio, make your
changes and save them as `output/relay_trial.zmx`. Pass that lens with the
same job parameters.

```powershell
python -m system_design verify output/relay_verified/recheck.json --lens output/relay_trial.zmx --output-dir output/relay_trial_verified
```

- For your own job, set `model` to an example name, a JSON prescription, or a
  saved `.zmx` or `.zos` lens. Resolve a relative model filename from the
  job file's folder. A `--lens` override is relative to your terminal.
- `coverage` sets minimum configuration, field and wavelength counts. Field
  and wavelength minima apply in every configuration. The tool measures all
  cases that are present and also flags missing rows in the results.
- `ray_limits` accepts `max_rms_um`, `min_pass_fraction`, `min_opl_mm`
  and `max_opl_mm`. The OPL bounds apply to the chief ray between the
  optional `path.from` and `path.to` surfaces. A blank chief-ray OPL fails
  a specified path limit. The same absolute limits work with
  `review-analysis --min-opl-mm` and `--max-opl-mm`.
- Include `image_quality` to run FFT MTF and PSF. Use `mtf_targets` to
  list `[frequency_lp_mm, minimum_mtf]` pairs or enter a detector pitch
  and minimum Nyquist MTF. The sample job demonstrates both.

`FAIL` indicates a case or coverage check missed its criteria. `ERROR`
identifies a run or report that could not complete. Both return exit code 1
and retain the available results. Jobs without optical limits report
`MEASURED` when all measurements complete successfully.

## Compare two 1× relays

```powershell
python -m system_design analyze broadband_singlet_relay
python -m system_design analyze achromatic_relay
```

Both models use a 6 mm entrance pupil, 40 mm effective focal lengths at
587.6 nm and matching field heights and wavelengths. The achromatic version
uses `doublet()` from `system_design/optics.py`. Its second optic is flipped.
The design brings the paraxial F and C back focal distances together.
Use the spot reports to compare the actual aberrations and residual colour.
[SCHOTT N-BK7](https://us.shop.schott.com/advanced-optics/en/Optical-Glass/SCHOTT-N-BK7/c/glass-SCHOTT%20N-BK7%C2%AE) · [SCHOTT N-F2](https://us.shop.schott.com/advanced-optics/en/Optical-Glass/N-F2/c/glass-N-F2)

In a Python `Design`, put an optic in `surfaces` and call `with_gap(mm)` to
set the air distance after it. For example, use
`singlet(focal_length=40).with_gap(35)`. Existing raw `Surface` rows still use
signed sequential thicknesses.

## Sweep the 4f relay

```powershell
python -m system_design sweep-relay --plan
python -m system_design sweep-relay --spacing-mm 0.1 --defocus-mm 0.1 --decenter-mm 0.05 --tilt-deg 0.1
```

Each span is a positive half-range around nominal. Set a span to zero to
omit that perturbation. The sweep changes one parameter at a time and holds
the lens clear radius at 8 mm. Spacing moves lens 2 with the image plane
fixed. Defocus moves the image plane. The other trials translate lens 2 in Y
or tilt it about its front vertex around X.

`output/relay_sensitivity/relay_sweep.csv` gives each trial's spot and pass
fraction relative to the same nominal field and wavelength. `relay_ranking.csv`
puts unmeasurable cases first, then ranks by the largest RMS spot increase.
The ranking applies to the supplied spans.

## Write or generate a JSON design recipe

```powershell
python -m system_design check my_designs/broadband_singlet_relay.json
python -m system_design build my_designs/broadband_singlet_relay.json
```

Copy the example and change the labelled values. Keep `version` set to 1
and list parts in encounter order. Distances are in mm, angles are in
degrees, and wavelengths are in µm. A missing or null `object_distance_mm`
means infinity. For a radius, JSON `null` means a flat surface.

Each part has a `type`, keyword arguments for that optic, and an optional
`air_after_mm`. Version 1 supports `stop`, `marker`, `singlet`,
`plano_convex`, `doublet`, `window`, `ideal_lens`, and `fold_mirror`.
Run `check` on a recipe generated by AI to see the resulting surface list,
stop, field and wavelength counts before building. To set the output file,
pass `--save-as` on the command line. The default uses the recipe's filename.
