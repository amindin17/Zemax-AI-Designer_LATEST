# Non-sequential polygon scanner

**Laser → polygon wheel → slit → fold mirror → 1× 4f relay → 2× objective → detector**

The model is defined in
[`my_designs/polygon_scanner.py`](../my_designs/polygon_scanner.py).
Edit the dimensions in the block at the top of that file. The example uses
a 532 nm collimated 2 mm beam, eight reflective facets and a physical
8 × 1 mm slit. The 8 mm dimension follows the scan at the slit.

## Build in the OpticStudio GUI

Open a fresh system in OpticStudio. On the **Programming** tab, enable
**Interactive Extension**. Run from PyCharm's terminal or PowerShell in the folder containing `README.md`.

```powershell
python -m system_design build polygon_scanner
```

The script builds in your open OpticStudio window, saves
`output/polygon_nsc.zmx`, and reports the detector flux at configuration 1.
It opens NSC 3D Layout when available. Once the Python process finishes,
use the **configuration arrows** at the top of the Non-Sequential
Component Editor to step through the wheel positions. For detector data
at another position, select that configuration, clear the detectors,
and run **Analyze → Ray Trace**. Open **Detector Viewer** for **Slit image
detector**.

| Configuration | Mechanical wheel angle |
|---|---:|
| 1 | 0° |
| 2 | −2° |
| 3 | +2° |
| 4 | −4° |
| 5 | +4° |

In **Setup → Multiple Configuration Editor**, the `NPOS` row controls
the Y tilt of **Polygon hub**. Each facet is positioned relative to that
hub, so the wheel rotates as a unit. The slit and the rest of the bench
stay fixed. The larger angles are useful for observing clipping.
[OpticStudio configuration controls](https://ansyshelp.ansys.com/public/Views/Secured/Zemax/v252/en/OpticStudio_User_Guide/OpticStudio_Help/topics/Multiple_Configuration_Editor.html)

## Set your own angles

Edit `POLYGON_ANGLES_DEG` near the top of the Python file, or pass a list
on the command line. The first entry is the active position after the
build. Set `POLYGON_FACETS` there too if using a different wheel, such as
a 12-facet polygon.

```powershell
python -m system_design build polygon_scanner --angles-deg=0,-1,1
```

Use `python -m system_design check polygon_scanner` to preview offline. Both
commands accept `--angle-deg 2` for a single angle. For a build in a separate
OpticStudio instance, add `--mode standalone`. Use `--save-as output/my_scan.zmx`
to keep a separate copy.

## Inspect the optical path

- At zero angle the laser travels along +Z, facet 1 sends it along +X
  through the slit, and the fold turns it back to +Z along the centre
  line of the lenses. All eight mirror rectangles rotate about a common
  hub. The model represents the reflective side faces of the wheel.
- Four absorbing rectangles form the slit opening. The beam fills only
  part of its 8 mm length and clips at its 1 mm width. Changing wheel
  angle moves the beam along the slit and can clip it at the ends.
- Two 40 mm N-BK7 singlets image the slit at 1× through the folded 4f
  relay. The 30 mm objective images that intermediate plane at **2×
  transverse magnification**. The relay and objective each invert
  their image. Spacings use the front and back focal distances of the
  thick lenses. The detector measures the illuminated portion of the
  slit image.
- The example uses geometric rays from a uniform collimated source.
  The detector signal is a flux measurement for the stated model,
  including its apertures and default optical surfaces.

The geometry and first-order magnification were checked offline.
Verify the native trace and detector image in your Windows OpticStudio
installation.
[OpticStudio NSC overview](https://ansyshelp.ansys.com/public/Views/Secured/Zemax/v26103/en/OpticStudio_User_Guide/OpticStudio_Help/topics/Non_sequential_Overview.html)
