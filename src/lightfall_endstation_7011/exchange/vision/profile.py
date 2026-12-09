"""Sub-pixel shift between two 1-D profiles.

The LL holder is a rigid, textured body (screw heads, holes, edges). Averaging the image
gradient across one axis of a region gives a 1-D edge profile along the other axis; when
the body moves, the profile shifts. Normalized cross-correlation over a bounded lag
range, refined with a parabola through the peak, measures that shift to a few
hundredths of a pixel on the recorded footage.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from lightfall_endstation_7011.exchange.vision.roi import Roi


@dataclass(frozen=True)
class ProfileShift:
    """Result of :func:`profile_shift`.

    ``shift_px`` is positive when the features in ``current`` sit at larger indices
    than in ``reference`` (down for a vertical profile, right for a horizontal one).
    ``score`` is the normalized correlation at the peak (1.0 = identical shape); a low
    score means the two profiles do not show the same thing (occlusion, wrong slot).
    ``at_limit`` is True when the peak sits at ±max_lag, i.e. the true shift may be larger.
    A shift well beyond ``max_lag`` does not reliably peak at the limit; it shows as a low
    ``score``. Callers must reject a result when *either* flag says so.
    """

    shift_px: float
    score: float
    at_limit: bool


def edge_profile(frame: np.ndarray, roi: Roi, axis: str) -> np.ndarray:
    """Gradient profile of ``roi`` along ``axis`` ("y" for vertical, "x" for horizontal)."""
    region = roi.crop(frame)
    if axis == "y":
        return np.diff(region.mean(axis=1))
    if axis == "x":
        return np.diff(region.mean(axis=0))
    raise ValueError(f"axis must be 'x' or 'y', not {axis!r}")


def profile_shift(reference: np.ndarray, current: np.ndarray, max_lag: int = 40) -> ProfileShift:
    """Measure how far ``current`` is shifted relative to ``reference``."""
    ref = np.asarray(reference, dtype=np.float64)
    cur = np.asarray(current, dtype=np.float64)
    if ref.shape != cur.shape or ref.ndim != 1:
        raise ValueError(f"profiles must be 1-D and equal length: {ref.shape} vs {cur.shape}")
    n = ref.size
    if n <= 2 * max_lag + 8:
        raise ValueError(f"profile of length {n} is too short for max_lag={max_lag}")

    # Compare the central part of the reference against windows of the current profile.
    core = ref[max_lag:n - max_lag]
    core = core - core.mean()
    core_norm = np.linalg.norm(core)
    lags = np.arange(-max_lag, max_lag + 1)
    scores = np.empty(lags.size)
    for i, lag in enumerate(lags):
        win = cur[max_lag + lag:n - max_lag + lag]
        win = win - win.mean()
        denom = core_norm * np.linalg.norm(win)
        scores[i] = float(core @ win / denom) if denom > 0 else 0.0

    k = int(scores.argmax())
    shift = float(lags[k])
    if 0 < k < lags.size - 1:
        a, b, c = scores[k - 1], scores[k], scores[k + 1]
        curvature = a - 2 * b + c
        if curvature < 0:
            shift += 0.5 * (a - c) / curvature
    return ProfileShift(
        shift_px=float(shift), score=float(scores[k]), at_limit=k in (0, lags.size - 1)
    )
