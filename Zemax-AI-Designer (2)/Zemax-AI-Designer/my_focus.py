"""Preview a new image-plane position for the sequential lens open in OpticStudio."""

from system_design.focus import refocus

# Open a sequential lens in OpticStudio and enable Programming > Interactive Extension.
# Run this file in PyCharm. The trial and before/after CSVs go to output/refocus/.
SPAN_MM = 1.0            # Search 1 mm upstream and downstream of the image plane
STEPS = 9                # Keep this odd so the starting position is included
PUPIL_GRID = 11          # Use a larger odd number for finer ray sampling
PREVIEW_ONLY = True      # Set False to review and save a separate lens file
SAVE_AS = "output/refocused.zmx"

if __name__ == "__main__":
    raise SystemExit(refocus(span_mm=SPAN_MM, steps=STEPS, samples_across=PUPIL_GRID,
                            preview_only=PREVIEW_ONLY, save_as=SAVE_AS))
