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
For a saved lens with several configurations, select one with `--configuration`.

For the Michelson, run `python -m system_design fringes`. The offline CSV
contains the modelled OPL of the three returns at the camera centre and the
two sample-minus-reference differences.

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
