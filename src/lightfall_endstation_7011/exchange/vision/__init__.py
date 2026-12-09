"""Camera measurements for the sample exchanger.

All detectors take 2-D grayscale ``numpy`` frames and regions given as fractions of the
frame (:class:`Roi`), so one configuration survives a change of camera binning.

- :mod:`.profile` — sub-pixel shift between two 1-D edge profiles (the shared core)
- :mod:`.deflection` — vertical dock deflection against a pre-approach baseline
- :mod:`.alignment` — horizontal slot offset against a taught slot template
- :mod:`.calibration` — pixel/mm scale from frames at known motor positions
- :mod:`.gripper` — gripper open/closed from the collar band at the grab height
"""
from lightfall_endstation_7011.exchange.vision.alignment import (
    AlignmentReading,
    SlotTemplate,
    alignment_offset,
)
from lightfall_endstation_7011.exchange.vision.calibration import Calibration, fit_scale
from lightfall_endstation_7011.exchange.vision.deflection import (
    DeflectionLevel,
    DeflectionReading,
    DeflectionTracker,
)
from lightfall_endstation_7011.exchange.vision.gripper import (
    GripperDetector,
    GripperReading,
    GripperState,
)
from lightfall_endstation_7011.exchange.vision.profile import ProfileShift, profile_shift
from lightfall_endstation_7011.exchange.vision.roi import Roi

__all__ = [
    "AlignmentReading",
    "Calibration",
    "DeflectionLevel",
    "DeflectionReading",
    "DeflectionTracker",
    "GripperDetector",
    "GripperReading",
    "GripperState",
    "ProfileShift",
    "Roi",
    "SlotTemplate",
    "alignment_offset",
    "fit_scale",
    "profile_shift",
]
