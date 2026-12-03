# Dual-scanner laser ophthalmoscope

```text
Collimated laser → vertical polygon facet → 4f relay → horizontal galvo at F1
                                                         ↓
                                                   Off-axis ellipsoid → eye pupil at F2
```

This is a first sequential model of the forward illumination path specified
for the project. The two-focus scanner-to-pupil geometry follows the principle
described in the [Optos patent application US20260060541A1](https://patents.google.com/patent/US20260060541A1/en).
The relay uses the requested pair of refractive lenses.

## Build the nominal model

From the repository root, use your existing project Python environment.

```powershell
python -m system_design check optos_slo
```

Open a fresh sequential system in OpticStudio and enable **Programming →
Interactive Extension**. Then run:

```powershell
python -m system_design build optos_slo
```

The model opens in the 3D layout and saves to `output/optos_slo.zmx`. The
launch is a single on-axis collimated field with a 2 mm entrance pupil
diameter at 532 nm. Edit `POLYGON_DEG` and `GALVO_DEG` at the top of
[`my_designs/optos_slo/design.py`](../my_designs/optos_slo/design.py) to build a different static position. These are
mechanical rotations from the nominal position. Each scanner uses a
90° nominal fold with tilt-in and tilt-out breaks whose sum stays fixed
during the scan. The polygon model rotates a single ideal facet about a
fixed beam intercept. A physical polygon wheel would also introduce facet
translation and transitions. [Ansys scanning-mirror guide](https://optics.ansys.com/hc/en-us/articles/42661771974931-How-to-model-a-scanning-mirror)

## Check the conjugates

| Plane | What to look for |
|---|---|
| Common 4f focal plane | The lenses focus the collimated input beam here at an angle-dependent position. |
| Horizontal galvo, F1 | The relay images the polygon pivot onto the galvo. Its chief-ray intercept should stay near the pivot during vertical scan. |
| Ellipsoidal mirror | The intercept moves across a 50 mm diameter off-axis aperture. The aperture selects part of the parent conic in its local XY coordinates. |
| Eye pupil, F2 | The chief ray pivots near the pupil centre while its incidence angle changes. The plane is perpendicular to the nominal reflected chief ray. |

The relay uses two 40 mm effective-focal-length N-BK7 singlets in a
nominal 1× relay. Spacings use the focal distances from each lens vertex
for a 5 mm thick symmetric lens. Update the relay design index if you
change the glass or wavelength.
[SCHOTT N-BK7 data](https://media.schott.com/api/public/content/41e799d0bf874807a0bb8e702fbb75b5?v=54856406)

The ellipsoid's axial focal distances from the parent vertex are 140
and 60 mm. On the incident side its signed vertex radius is −84 mm,
and its conic constant is −0.16. The nominal ray from F1 hits the conic
at local `y = +55.688 mm`. A circular aperture centred there selects the
used patch. The F2 coordinate break rotates the eye pupil plane at the focus.
[Ansys elliptical-mirror guide](https://optics.ansys.com/hc/en-us/articles/43071131938067-How-to-model-an-ellipse-using-the-Conjugate-Surface)

## Sweep the scan and tune the relay

The scan opens its own standalone OpticStudio session. It builds
nine static prescriptions by default using every combination of −3°, 0°
and +3° mechanical on the two scanners.

```powershell
python -m system_design scan-optos
```

Open `output/optos_slo_scan.csv` to see the F1 chief-ray offset, F2
pupil walk, X and Y incidence angles and geometric footprint. The scan
samples 81 rays per position, excludes failed and vignetted rays from the
footprint, and reports the fraction of **all** samples that reach the
4 mm test pupil. This pass fraction uses equally weighted geometric rays.
The CSV records the chief-ray error and vignette codes from OpticStudio.

Give each axis a comma-separated list to change the scan points.

```powershell
python -m system_design scan-optos --polygon-deg=-4,0,4 --galvo-deg=-2,0,2
```

Run the optimiser to tune the relay independently of the nominal design.

```powershell
python -m system_design optimise-optos
```

The optimiser shifts lens 2 along the beam by up to ±2 mm. The polygon,
galvo, ellipsoid and pupil positions stay fixed. It evaluates each shift
over the scan, rejects candidates with failed chief rays, ranks the
remaining candidates by their lowest sampled pupil pass fraction, and
breaks ties by their largest pupil walk. The selected nominal lens and
winning scan save to `output/optos_slo_optimised.zmx` and
`output/optos_slo_optimised_scan.csv`. Use `--span-mm` and `--steps` to
adjust the search.

For a reference check, an independent geometric trace of the nominal
prescription predicted a centred chief ray at zero command and about
0.080 mm maximum pupil walk over the nine default scan positions.
Verify those values on your OpticStudio installation.

The image surface is the eye pupil. Retinal spot size, PSF, MTF and
aberrations will need an eye prescription and a retinal surface.
System imaging metrics also need the collection path and detector
aperture. Relay spacing changes can alter the beam vergence at the pupil,
so revisit the merit function when adding the retinal model.
