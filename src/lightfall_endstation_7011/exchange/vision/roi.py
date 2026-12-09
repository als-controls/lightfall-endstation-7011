"""Regions of interest given as fractions of the frame."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Roi:
    """Axis-aligned region, each bound a fraction in [0, 1] of frame width/height."""

    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        if not (0.0 <= self.x0 < self.x1 <= 1.0 and 0.0 <= self.y0 < self.y1 <= 1.0):
            raise ValueError(f"invalid ROI {self}")

    def crop(self, frame: np.ndarray) -> np.ndarray:
        """Return the region of a 2-D frame as float64."""
        if frame.ndim != 2:
            raise ValueError(f"expected a 2-D grayscale frame, got shape {frame.shape}")
        h, w = frame.shape
        r0, r1 = int(round(self.y0 * h)), int(round(self.y1 * h))
        c0, c1 = int(round(self.x0 * w)), int(round(self.x1 * w))
        if r1 - r0 < 3 or c1 - c0 < 3:
            raise ValueError(f"ROI {self} is too small for a {w}x{h} frame")
        return frame[r0:r1, c0:c1].astype(np.float64)
