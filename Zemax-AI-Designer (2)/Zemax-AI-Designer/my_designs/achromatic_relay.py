"""A 1× inverted relay made from two visible-band cemented doublets."""

from system_design.lens_builder import Design, run, stop
from system_design.optics import doublet, marker

# The design uses catalog glass indices from SCHOTT at the F, d and C lines.
# The radii give 40 mm EFL at d and bring the paraxial F and C back foci together.
FRONT_FOCUS_MM = 40.656102
BACK_FOCUS_MM = 35.216750
WAVELENGTHS_UM = (0.4861, 0.5876, 0.6563)

first_lens = doublet(r1=16.825091, r2=-16.600076, r3=float("inf"), t1=4.0, t2=2.5,
                     glass1="N-BK7", glass2="N-F2", name="doublet 1")
second_lens = first_lens.flipped()

# The second doublet faces the first. Its front focal distance is therefore
# the first doublet's back focal distance.
design = Design(
    title="Achromatic 4f relay, 1x inverted",
    object_distance=FRONT_FOCUS_MM,
    aperture_value=6.0,
    field_type="object_height",
    fields=[0.0, 1.0, 2.0],
    wavelengths_um=WAVELENGTHS_UM,
    primary_wavelength=2,
    surfaces=[
        stop(name="aperture stop"),
        first_lens.with_gap(BACK_FOCUS_MM),
        marker("Fourier plane").with_gap(BACK_FOCUS_MM),
        second_lens.with_gap(FRONT_FOCUS_MM),
    ],
    ray_check_at=["Fourier plane", "image"],
    save_as="output/achromatic_relay.zmx",
)

if __name__ == "__main__":
    raise SystemExit(run(design))
