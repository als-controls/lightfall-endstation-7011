"""Dock deflection: the stand-in for the contact sensor the hardware lacks.

The LL dock is springy. On the recorded retrieve, the LL body moved ~2 px *up* (native
resolution) the moment the grabber touched the peg, stayed there while the gripper
closed, moved ~3 px *down* while the pin was pulled out (friction), then settled. The
image noise is about ±0.05 px. So, measured against a baseline frame taken before the
approach:

- leaving the baseline by more than ``contact_mm`` means contact;
- more than ``soft_mm`` means stop and hold (ask a human);
- more than ``hard_mm`` means abort.

Measure only while LL Z is stationary: when the holder slides sideways its features
change and the vertical profile no longer compares like with like (``score`` drops).

Sign convention: ``deflection_mm`` > 0 is the dock pushed **up** (toward the chamber),
< 0 is pulled **down**.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import numpy as np

from lightfall_endstation_7011.exchange.vision.profile import edge_profile, profile_shift
from lightfall_endstation_7011.exchange.vision.roi import Roi


class DeflectionLevel(str, Enum):
    FREE = "free"          # within contact threshold of the baseline
    CONTACT = "contact"    # touched, within the safe range
    SOFT = "soft"          # stop advancing, hold, ask a human
    HARD = "hard"          # abort
    INVALID = "invalid"    # the measurement can't be trusted (low score / off-range)


@dataclass(frozen=True)
class DeflectionReading:
    deflection_px: float
    deflection_mm: float
    score: float
    level: DeflectionLevel


class DeflectionTracker:
    """Track vertical dock deflection relative to a baseline frame.

    ``roi`` must cover a stretch of the LL body's horizontal edges and stay clear of the
    grabber, peg and gripper collar at every grabber height. ``px_per_mm`` is the
    vertical image scale (the horizontal one from :func:`fit_scale` is a fine first
    estimate). The thresholds are in mm of dock deflection, either direction.
    """

    def __init__(
        self,
        roi: Roi,
        px_per_mm: float,
        contact_mm: float,
        soft_mm: float,
        hard_mm: float,
        min_score: float = 0.9,
        max_lag: int = 20,
    ) -> None:
        if not 0 < contact_mm < soft_mm < hard_mm:
            raise ValueError("need 0 < contact_mm < soft_mm < hard_mm")
        if px_per_mm <= 0:
            raise ValueError("px_per_mm must be positive")
        self.roi = roi
        self.px_per_mm = px_per_mm
        self.contact_mm = contact_mm
        self.soft_mm = soft_mm
        self.hard_mm = hard_mm
        self.min_score = min_score
        self.max_lag = max_lag
        self._baseline: np.ndarray | None = None

    @property
    def has_baseline(self) -> bool:
        return self._baseline is not None

    def set_baseline(self, frame: np.ndarray) -> None:
        """Record the undeflected dock. Call with the grabber clear of the LL."""
        self._baseline = edge_profile(frame, self.roi, "y")

    def measure(self, frame: np.ndarray) -> DeflectionReading:
        if self._baseline is None:
            raise RuntimeError("set_baseline() before measure()")
        result = profile_shift(self._baseline, edge_profile(frame, self.roi, "y"), self.max_lag)
        up_px = -result.shift_px  # image y grows downward
        up_mm = up_px / self.px_per_mm
        if result.score < self.min_score or result.at_limit:
            level = DeflectionLevel.INVALID
        else:
            level = self.classify(up_mm)
        return DeflectionReading(float(up_px), float(up_mm), result.score, level)

    def classify(self, deflection_mm: float) -> DeflectionLevel:
        size = abs(deflection_mm)
        if size >= self.hard_mm:
            return DeflectionLevel.HARD
        if size >= self.soft_mm:
            return DeflectionLevel.SOFT
        if size >= self.contact_mm:
            return DeflectionLevel.CONTACT
        return DeflectionLevel.FREE
