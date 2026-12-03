"""Simple N-BK7 singlet with three fields and wavelengths."""
import sys

from system_design.lens_builder import Design, lens, run

design = Design(
    title="Singlet f~58 mm",
    aperture_type="epd",
    aperture_value=10.0,
    field_type="angle",
    fields=[0, 5, 10],
    wavelengths_um=[0.4861, 0.5876, 0.6563],
    primary_wavelength=2,
    surfaces=[
        lens(r1=60.0, r2=-60.0, center_thickness=5.0, material="N-BK7",
             air_after=45.0, name="singlet"),
    ],
    ray_check_at=["image"],
    layout="3d",
    save_as="output/singlet.zmx",
)

if __name__ == "__main__":
    sys.exit(run(design))
