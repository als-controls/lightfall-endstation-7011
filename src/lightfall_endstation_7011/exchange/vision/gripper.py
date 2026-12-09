"""Gripper open/closed from the camera.

The EPS gives only the *commanded* state (``BL0701:Gripper:OpenCmd``); nothing senses
the jaws. On cam-LL, closing brings a darker collar into a band just below the holder,
visible while the grabber is at the grab height (Z ≈ 27.8–28). In all three recordings
the collar band's mean brightness, divided by a reference band just above it, read
≈ 0.74 open and ≈ 0.55 closed, switching within one frame.

The detector is only meaningful at the grab height; the sequencer must not call it
elsewhere. Between the two thresholds it answers UNKNOWN rather than guess.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import numpy as np

from lightfall_endstation_7011.exchange.vision.roi import Roi


class GripperState(str, Enum):
    OPEN = "open"
    CLOSED = "closed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class GripperReading:
    ratio: float
    state: GripperState


class GripperDetector:
    def __init__(
        self,
        collar_roi: Roi,
        reference_roi: Roi,
        closed_below: float = 0.62,
        open_above: float = 0.68,
    ) -> None:
        if not 0 < closed_below < open_above:
            raise ValueError("need 0 < closed_below < open_above")
        self.collar_roi = collar_roi
        self.reference_roi = reference_roi
        self.closed_below = closed_below
        self.open_above = open_above

    def measure(self, frame: np.ndarray) -> GripperReading:
        reference = float(self.reference_roi.crop(frame).mean())
        if reference <= 1.0:  # dark frame: lights off or camera blocked
            return GripperReading(ratio=float("nan"), state=GripperState.UNKNOWN)
        ratio = float(self.collar_roi.crop(frame).mean()) / reference
        if ratio < self.closed_below:
            state = GripperState.CLOSED
        elif ratio > self.open_above:
            state = GripperState.OPEN
        else:
            state = GripperState.UNKNOWN
        return GripperReading(ratio=ratio, state=state)
