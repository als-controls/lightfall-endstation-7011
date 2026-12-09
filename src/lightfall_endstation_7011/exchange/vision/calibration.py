"""Image scale from frames taken at known motor positions."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np


@dataclass(frozen=True)
class Calibration:
    """Linear map between a motor's position and the image shift it causes.

    ``px_per_mm`` is signed: on cam-LL, *decreasing* LL Z moves the holder's features to
    the right (+x), so it comes out negative. ``residual_px`` is the RMS fit error.
    """

    px_per_mm: float
    residual_px: float

    @property
    def scale(self) -> float:
        """Unsigned pixels per mm."""
        return abs(self.px_per_mm)

    def correction_mm(self, offset_px: float) -> float:
        """Motor move that cancels an image offset of ``offset_px``."""
        return float(-offset_px / self.px_per_mm)


def fit_scale(positions_mm: Sequence[float], shifts_px: Sequence[float]) -> Calibration:
    """Least-squares slope of image shift against motor position."""
    z = np.asarray(positions_mm, dtype=np.float64)
    s = np.asarray(shifts_px, dtype=np.float64)
    if z.shape != s.shape or z.size < 2:
        raise ValueError("need at least two (position, shift) pairs")
    if np.ptp(z) == 0:
        raise ValueError("positions must not all be equal")
    slope, intercept = np.polyfit(z, s, 1)
    residual = float(np.sqrt(np.mean((s - (slope * z + intercept)) ** 2)))
    return Calibration(px_per_mm=float(slope), residual_px=residual)
