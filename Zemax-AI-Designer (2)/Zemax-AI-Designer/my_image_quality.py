"""Measure the MTF and PSF of the sequential lens open in OpticStudio."""

from system_design.image_quality import image_quality

# Open reference_models/relay_4f.zmx and enable Programming > Interactive Extension.
# The CSV reports go to output/image_quality/. Set a case number to measure only that case.
CONFIGURATION = None
FIELD = None
WAVELENGTH = None
SAMPLING = 64
FREQUENCIES = (25, 50, 100)  # Image-space line pairs per mm

# Set targets when you have optical requirements, for example ((50, 0.30), (100, 0.15)).
MTF_TARGETS = ()
MAX_R80_UM = None
MIN_STREHL = None
PIXEL_PITCH_UM = None      # Adds the detector's Nyquist frequency when set
MIN_NYQUIST_MTF = None
SAVE_PSF_GRIDS = False
PLOT = False               # Install matplotlib in your project interpreter to enable this

if __name__ == "__main__":
    raise SystemExit(image_quality(configuration=CONFIGURATION, field=FIELD, wave=WAVELENGTH, sampling=SAMPLING,
                                   frequencies=FREQUENCIES, mtf_targets=MTF_TARGETS, max_r80_um=MAX_R80_UM,
                                   min_strehl=MIN_STREHL, pixel_pitch_um=PIXEL_PITCH_UM,
                                   min_nyquist_mtf=MIN_NYQUIST_MTF, save_psf=SAVE_PSF_GRIDS, plot=PLOT))
