"""Horizontal slot alignment against a taught template.

LL Z does not reproduce, so stored encoder positions can't put a slot under the grabber.
Instead a *slot template* is taught once: a frame captured when a human has confirmed
the slot is aligned. Later the service compares the live frame's horizontal edge profile
of the holder face with the template's and turns the offset into an LL Z correction.
The template is in image space, so encoder drift doesn't matter.

The correlation ``score`` also guards against the wrong slot or face: neighbouring slots
are 12 mm (~220 px native) apart, far beyond ``max_lag``, so a wrong slot shows up as a
low score or a peak at the lag limit, never as a small offset.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from lightfall_endstation_7011.exchange.vision.calibration import Calibration
from lightfall_endstation_7011.exchange.vision.profile import edge_profile, profile_shift
from lightfall_endstation_7011.exchange.vision.roi import Roi


@dataclass(frozen=True)
class SlotTemplate:
    """An aligned reference view of one slot."""

    slot: str
    profile: np.ndarray
    roi: Roi

    @classmethod
    def teach(cls, slot: str, frame: np.ndarray, roi: Roi) -> "SlotTemplate":
        return cls(slot=slot, profile=edge_profile(frame, roi, "x"), roi=roi)


@dataclass(frozen=True)
class AlignmentReading:
    slot: str
    offset_px: float
    correction_mm: float
    score: float
    trusted: bool


def alignment_offset(
    template: SlotTemplate,
    frame: np.ndarray,
    calibration: Calibration,
    min_score: float = 0.8,
    max_lag: int = 40,
) -> AlignmentReading:
    """Offset of ``frame`` from ``template`` and the LL Z move that cancels it.

    ``trusted`` is False when the score is below ``min_score`` or the peak hit the lag
    limit; the sequencer must then stop rather than move on ``correction_mm``.
    """
    result = profile_shift(template.profile, edge_profile(frame, template.roi, "x"), max_lag)
    trusted = result.score >= min_score and not result.at_limit
    return AlignmentReading(
        slot=template.slot,
        offset_px=result.shift_px,
        correction_mm=calibration.correction_mm(result.shift_px),
        score=result.score,
        trusted=trusted,
    )
