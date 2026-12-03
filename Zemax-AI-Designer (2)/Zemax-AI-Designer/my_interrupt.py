"""Add optics to the system that is open in OpticStudio. Press the green Run arrow.

1. Open a sequential lens in millimetres and enable Interactive Extension.
2. Edit the EDITS list below and run this file. The changes go to a secondary copy.
3. Read the preview. Type y to save a new lens file, then open that file to see the layout.

before=      the surface number, or its Comment text, that the optic goes in front of
gap_before=  mm from the previous surface to the optic (leave out to centre it)
turn=        for mirrors: "+y", "-y", "+x" or "-x", the local direction the beam turns to
"""

from system_design.interrupt import apply, place, search_catalog
from system_design.optics import *  # noqa: F403  (all the parts: singlet, fold_mirror, thorlabs, ...)

ASK_FIRST = True     # Show the changes and wait for "y" before saving
PREVIEW_ONLY = False  # True previews the copy and then discards it
SAVE_AS = None        # New filename, or use a unique name under output/edits/
BASE_CONFIGURATION = None  # Inherit from the open configuration, or enter its number

# To browse a vendor catalogue instead of editing, set e.g. ("THORLABS", 50) and run.
# The second value is the focal length in mm (None lists everything). Nothing is changed.
SEARCH_CATALOG = None

EDITS = [
    # place(fold_mirror(turn="+y"), before="Fourier plane"),
    # place(fold_mirror(turn="+y"), before=3),
    place(grating(lines_per_mm=600, order=1, tilt=10), before=2)
    # place(thorlabs("354280-A"), before=4)                      # plano-convex, f = 100 mm
]

# ---- Copy any line into EDITS and change the numbers ------------------------
# Stock lenses from OpticStudio's catalogues (Libraries > Lens Catalogs)
#   place(thorlabs("LA1050"), before=4)                      # plano-convex, f = 100 mm
#   place(thorlabs("AC254-050-A"), before=4)                 # achromatic doublet, f = 50 mm
#   place(thorlabs("AC254-050-A").flipped(), before=4)       # same lens turned round
#   place(catalog_lens("EDMUND OPTICS", "PART-NUMBER"), before=4)
# Lenses
#   place(singlet(focal_length=50), before=4, gap_before=10)
#   place(plano_convex(focal_length=100), before=6)
#   place(doublet(r1=33.3, r2=-22.3, r3=-291.1, t1=9.0, t2=2.5, glass1="N-BAF10", glass2="N-SF6HT"), before=4)
#   place(asphere(r1=48.1, r2=-69.1, thickness=10, terms1=(0, -1.5e-5)), before=4)
#   place(group(singlet(focal_length=40), 10, singlet(focal_length=60)), before=4)
#   place(apochromat_triplet(), before=4)
#   place(relay_1to1(), before=4)                            # needs a gap longer than 70 mm
# Mirrors, prisms, gratings
#   place(fold_mirror(turn="-y"), before=6)
#   place(fold_mirror(turn="+x"), before=6)
#   place(mirror(radius=-200, fold_angle=10, turn="+y"), before=6)
#   place(scan_mirror(scan_angle=5, turn="+y"), before=4)
#   place(scan_mirror(turn="+y"), before="Fourier plane", mechanical_angles_deg=[-2, 0, 2])
#   place(fold_mirror(turn="+y"), before="Fourier plane", fold_angles_deg=[40, 45, 50])
#   place(right_angle_prism(face=20), before=4)
#   place(grating(lines_per_mm=600, order=1, tilt=10), before=4)

if __name__ == "__main__":
    if SEARCH_CATALOG:
        raise SystemExit(search_catalog(*SEARCH_CATALOG))
    raise SystemExit(apply(EDITS, ask_first=ASK_FIRST, save_as=SAVE_AS, preview_only=PREVIEW_ONLY,
                           base_configuration=BASE_CONFIGURATION))
