# Galvo-scanned dual-wavelength interferometer

This example uses a reflection Michelson in OpticStudio non-sequential mode.
The collimated source reflects from a galvo into a coated 50/50 plate
splitter. The transmitted arm goes to a 1 mm N-BK7 sample with two
reflecting interfaces. The other arm returns from the reference mirror.
The returns recombine and reach **Fringe camera**. A 0.055° reference mirror
tilt creates a small crossing angle and visible spatial fringes.
[Ansys reflection interferometer example](https://optics.ansys.com/hc/en-us/articles/42661750157075-How-to-model-an-Optical-Coherence-Tomography-system)

## Build and view fringes in OpticStudio

Use your project Python environment. From the project folder, preview
the angle, wavelength, sample position and thickness for each configuration.

```powershell
python -m system_design check interferometer
```

Open a fresh OpticStudio system and enable **Interactive Extension** on
the **Programming** tab. Run:

```powershell
python -m system_design build interferometer
```

The script saves `output/interferometer_nsc.zmx`, traces configuration 1,
and opens **Fringe camera** in Detector Viewer with **Coherent Irradiance**
when available. If opening the viewer yourself, select **Fringe camera**
and set **Data → Coherent Irradiance**. Use an **NSC 3D Layout** with
**Split NSC Rays** enabled to follow both arms.

1. Select a configuration with the arrows at the top of the NSC editor.
2. In **Analyze → Ray Trace**, enable **Split NSC Rays** and **Use Polarization**.
   Use **Clear & Trace** to give the selected configuration fresh detector data.
3. Update Detector Viewer. Compare fringe position, spacing and contrast
   with the nominal pose at the same wavelength. Keep the display scale
   fixed when comparing contrast.
   [Detector Viewer help](https://ansyshelp.ansys.com/public/Views/Secured/Zemax/v26103/en/OpticStudio_User_Guide/OpticStudio_Help/topics/Detector_Viewer.html)

| Experiment | 850 nm | 1300 nm | What the configuration changes |
|---|---:|---:|---|
| Nominal | 1 | 14 | 0° galvo, zero sample shift, 1 mm plate |
| Angle | 2–5 | 15–18 | Galvo mechanical angle from −0.15° to +0.15°. The external angle at the sample is twice that. |
| Axial | 6–9 | 19–22 | Front and back interfaces translate together by −0.30, −0.15, +0.15, or +0.30 µm. |
| Thickness | 10–13 | 23–26 | Front interface stays at its nominal position. The rear interface moves by the thickness change. |

Change the experiment lists and nominal dimensions at the top of
[`my_designs/interferometer/design.py`](../my_designs/interferometer/design.py). The two bands use separate
configurations because the OpticStudio coherent detector sums ray fields
irrespective of wavelength. A real broadband camera would add the two
independent irradiances with its own spectral response.
[OpticStudio coherent detector help](https://ansyshelp.ansys.com/public/Views/Secured/Zemax/v26103/en/OpticStudio_User_Guide/OpticStudio_Help/topics/Detector_Rectangle_Object.html)

## Predict the three sweeps offline

```powershell
python -m system_design fringes
```

Open `output/interferometer/interferometer_configurations.csv` to compare
predicted overlap and optical path difference for each configuration number
in the built model. Open `output/interferometer/fringe_sweeps.csv` for fringe pitch, optical
path lengths and differences at the camera centre, beam overlap, visibility
and centre intensity. The
dual-band intensity column assumes equal source powers and equal
detector response. With Matplotlib installed, the script also writes
`output/interferometer/fringe_sweeps.png`. Each sweep plot shows the
camera's centre row as a function of the swept parameter.
[View the predicted fringe plots](interferometer_fringe_sweeps.png)

- **Angle sweep.** The galvo sits before the splitter, so both returns
  steer. The footprint moves across the detector and the phase changes.
  The spatial fringe pitch depends mainly on the reference mirror tilt.
- **Axial sweep.** At normal incidence both sample returns acquire one
  fringe period for each translation of about 0.425 µm at 850 nm or
  0.650 µm at 1300 nm. Both values are half the vacuum wavelength.
- **Thickness sweep.** With the front surface fixed, the rear return
  gains one period for about 0.281 µm or 0.432 µm of thickness change.
  Those are the half-wavelengths inside N-BK7. The front and rear
  returns can reinforce or cancel, changing the fringe contrast.
  [SCHOTT N-BK7 dispersion data](https://media.schott.com/api/public/content/41e799d0bf874807a0bb8e702fbb75b5?v=54856406)

The offline calculation uses geometrical paths, an ideal splitter,
and the reference, front and first rear returns. Compare the movements
and periods with the live trace. Absolute phase and contrast in
OpticStudio depend on coating phase, extra reflections and detector
sampling. This is dual-line interferometry on a known glass plate.
For depth-resolved OCT, extend the source to a broad or swept spectrum.
