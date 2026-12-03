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
