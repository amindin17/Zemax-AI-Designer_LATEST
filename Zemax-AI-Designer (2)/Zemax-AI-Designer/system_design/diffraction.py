"""Measurements on OpticStudio FFT MTF curves and linear PSF grids."""

from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass


@dataclass(frozen=True)
class MTFCurve:
    frequency: tuple[float, ...]
    tangential: tuple[float, ...]
    sagittal: tuple[float, ...]

    def at(self, frequency: float) -> tuple[float, float] | None:
        """Interpolate the two curves inside their sampled frequency range."""
        index = bisect_left(self.frequency, frequency)
        if index < len(self.frequency) and self.frequency[index] == frequency:
            return self.tangential[index], self.sagittal[index]
        if index == 0 or index == len(self.frequency):
            return None
        low, high = self.frequency[index - 1], self.frequency[index]
        portion = (frequency - low) / (high - low)
        tangential = self.tangential[index - 1] + portion * (self.tangential[index] - self.tangential[index - 1])
        sagittal = self.sagittal[index - 1] + portion * (self.sagittal[index] - self.sagittal[index - 1])
        return tangential, sagittal

    def _first_half_contrast(self, values: tuple[float, ...]) -> float | None:
        for i, (left, right) in enumerate(zip(values, values[1:])):
            if left >= 0.5 >= right:
                start, end = self.frequency[i:i + 2]
                return start if left == right else start + (end - start) * (left - 0.5) / (left - right)
        return None

    def half_contrast_frequencies(self) -> tuple[float | None, float | None]:
        """Return the first measured downward crossing of 0.5 for each curve."""
        return self._first_half_contrast(self.tangential), self._first_half_contrast(self.sagittal)


def mtf_curve(data) -> MTFCurve:
    """Read one tangential and one sagittal series from a ZOSPy DataFrame."""
    labels = [str(column[-1] if isinstance(column, tuple) else column).strip().casefold() for column in data.columns]
    if labels.count("tangential") != 1 or labels.count("sagittal") != 1:
        raise ValueError("Expected one tangential and one sagittal MTF series for the selected field.")
    t, s = labels.index("tangential"), labels.index("sagittal")
    frequency = tuple(float(value) for value in data.index)
    if (len(frequency) < 2 or any(not math.isfinite(f) or f < 0 for f in frequency)
            or any(a >= b for a, b in zip(frequency, frequency[1:]))):
        raise ValueError("The MTF frequencies must be finite, non-negative and increasing.")

    tangential, sagittal = [], []
    for row in data.itertuples(index=False, name=None):
        a, b = float(row[t]), float(row[s])
        if not (-1e-9 <= a <= 1.0 + 1e-9 and -1e-9 <= b <= 1.0 + 1e-9):
            raise ValueError("The FFT MTF contains missing or invalid modulation values.")
        tangential.append(max(0.0, min(a, 1.0)))
        sagittal.append(max(0.0, min(b, 1.0)))
    if len(tangential) != len(frequency):
        raise ValueError("The MTF series lengths do not match the frequency axis.")
    return MTFCurve(frequency, tuple(tangential), tuple(sagittal))


@dataclass(frozen=True)
class PSFGrid:
    """Native linear intensity on an image-space grid in micrometres."""

    x_um: tuple[float, ...]
    y_um: tuple[float, ...]
    intensity: tuple[tuple[float, ...], ...]


def _spacing(axis: tuple[float, ...]) -> float:
    if len(axis) < 2 or any(not math.isfinite(point) for point in axis):
        raise ValueError("The PSF axes must contain at least two finite coordinates.")
    step = axis[1] - axis[0]
    if step == 0 or any(not math.isclose(b - a, step, rel_tol=1e-6, abs_tol=1e-10)
                        for a, b in zip(axis, axis[1:])):
        raise ValueError("The PSF grid must have a uniform, nonzero pixel spacing.")
    return abs(step)


def psf_grid(data) -> PSFGrid:
    """Read native ZOSPy pixel centres and the linear intensity scale."""
    x = tuple(float(value) for value in data.columns)
    y = tuple(float(value) for value in data.index)
    rows = tuple(tuple(float(value) for value in row) for row in data.itertuples(index=False, name=None))
    if len(y) != len(rows) or any(len(row) != len(x) for row in rows):
        raise ValueError("The PSF grid shape does not match its coordinate axes.")
    if any(not math.isfinite(value) or value < 0 for row in rows for value in row):
        raise ValueError("The linear PSF contains missing or negative intensity values.")
    return PSFGrid(x, y, rows)


def psf_metrics(grid: PSFGrid) -> dict:
    """Measure sampled encircled energy about the PSF intensity centroid."""
    x, y, rows = grid.x_um, grid.y_um, grid.intensity
    dx, dy = _spacing(x), _spacing(y)
    total = math.fsum(value for row in rows for value in row)
    if total <= 0 or not math.isfinite(total):
        raise ValueError("The PSF grid contains no usable intensity.")
    cx = math.fsum(a * value for row in rows for a, value in zip(x, row)) / total
    cy = math.fsum(b * math.fsum(row) for b, row in zip(y, rows)) / total
    radial = sorted((math.hypot(a - cx, b - cy), value)
                    for b, row in zip(y, rows) for a, value in zip(x, row) if value > 0)
    cumulative, r50, r80 = 0.0, None, radial[-1][0]
    for radius, value in radial:
        cumulative += value
        if r50 is None and cumulative >= 0.5 * total:
            r50 = radius
        if cumulative >= 0.8 * total:
            r80 = radius
            break

    # The outermost pixels indicate how much of the sampled signal is near the boundary.
    edge = math.fsum((*rows[0], *rows[-1], *(r[0] for r in rows[1:-1]), *(r[-1] for r in rows[1:-1])))
    # Pixel centres are one half-cell inside the edge of the native rectangle.
    clearance = min(cx - min(x) + dx / 2, max(x) - cx + dx / 2,
                    cy - min(y) + dy / 2, max(y) - cy + dy / 2)
    return dict(
        psf_centroid_x_um=cx, psf_centroid_y_um=cy, psf_pixel_x_um=dx, psf_pixel_y_um=dy,
        psf_window_x_um=len(x) * dx, psf_window_y_um=len(y) * dy,
        psf_r50_um=r50, psf_r80_um=r80, psf_r80_inside_window=r80 <= clearance,
        psf_border_energy_fraction=edge / total, sampled_strehl=max(max(row) for row in rows),
    )
