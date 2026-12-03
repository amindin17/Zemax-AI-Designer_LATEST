"""Image a finite object through a pair of lenses with a common focal plane."""

from system_design.lens_builder import Design, biconvex_focal_distance, biconvex_lens, dummy, run, stop

FOCAL_LENGTH_1_MM = 40.0
FOCAL_LENGTH_2_MM = 40.0
LENS_THICKNESS_MM = 5.0
GLASS = "N-BK7"
WAVELENGTH_UM = 0.532
DESIGN_INDEX = 1.51947  # N-BK7 at 532 nm

# A symmetric thick lens has equal front and back vertex focal distances.
# Use these air gaps to put the object, Fourier plane and image at the foci.
focus_1_mm = biconvex_focal_distance(FOCAL_LENGTH_1_MM, LENS_THICKNESS_MM, DESIGN_INDEX)
focus_2_mm = biconvex_focal_distance(FOCAL_LENGTH_2_MM, LENS_THICKNESS_MM, DESIGN_INDEX)

design = Design(
    title=f"4f relay (f1={FOCAL_LENGTH_1_MM:g} mm, f2={FOCAL_LENGTH_2_MM:g} mm)",
    object_distance=focus_1_mm,
    aperture_type="epd",
    aperture_value=6.0,
    field_type="object_height",
    fields=[0.0, 1.0, 2.0],  # Y positions in mm at the object plane
    wavelengths_um=[WAVELENGTH_UM],
    surfaces=[
        stop(name="aperture stop"),  # At the first lens vertex
        biconvex_lens(FOCAL_LENGTH_1_MM, LENS_THICKNESS_MM, GLASS,
                      air_after=focus_1_mm, design_index=DESIGN_INDEX, name="lens 1"),
        dummy(thickness=focus_2_mm, name="Fourier plane"),
        biconvex_lens(FOCAL_LENGTH_2_MM, LENS_THICKNESS_MM, GLASS,
                      air_after=focus_2_mm, design_index=DESIGN_INDEX, name="lens 2"),
    ],
    ray_check_at=["Fourier plane", "image"],
    layout="3d",
    save_as="output/relay_4f.zmx",
)

if __name__ == "__main__":
    raise SystemExit(run(design))
