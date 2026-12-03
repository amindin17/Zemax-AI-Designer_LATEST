"""Try alignment changes on lens 2 of the 4f relay in OpticStudio."""

from system_design.alignment import Alignment, align_group
from system_design.alignment_sweep import sweep_alignment

# Open reference_models/relay_4f.zmx and enable Programming > Interactive Extension.
# For your own lens, use the Comments or surface numbers of its front and back.
FIRST_SURFACE = "lens 2 (f=40) front"
LAST_SURFACE = "lens 2 (f=40) back"
PIVOT_Z_MM = 0.0
RUN_SWEEP = True

# The sweep tries both signs of each error and saves CSVs under output/alignment_sweep/.
DECENTER_SPAN_MM = 0.05
TILT_SPAN_DEG = 0.1
AXIAL_SPAN_MM = 0.1
MAX_RMS_UM = None          # Optional maximum spot radius for each measured case
MIN_PASS_FRACTION = None   # Optional minimum sampled pupil pass fraction, from 0 to 1

# Set RUN_SWEEP to False to stage a single tilt/decentre of the group instead.
DECENTER_Y_MM = 0.05
TILT_X_DEG = 0.1
PREVIEW_ONLY = True
SAVE_AS = "output/aligned.zmx"

if __name__ == "__main__":
    if RUN_SWEEP:
        raise SystemExit(sweep_alignment(
            FIRST_SURFACE, LAST_SURFACE, decenter_mm=DECENTER_SPAN_MM, tilt_deg=TILT_SPAN_DEG,
            axial_mm=AXIAL_SPAN_MM, pivot_z_mm=PIVOT_Z_MM, max_rms_um=MAX_RMS_UM,
            min_pass_fraction=MIN_PASS_FRACTION,
        ))
    edit = Alignment(dy_mm=DECENTER_Y_MM, tilt_x_deg=TILT_X_DEG, pivot_z_mm=PIVOT_Z_MM)
    raise SystemExit(align_group(FIRST_SURFACE, LAST_SURFACE, edit, preview_only=PREVIEW_ONLY, save_as=SAVE_AS))
