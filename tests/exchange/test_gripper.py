"""Gripper open/closed at the grab height, across all three recordings."""
import numpy as np
import pytest

from lightfall_endstation_7011.exchange.vision import GripperDetector, GripperState

from .conftest import COLLAR_REF_ROI, COLLAR_ROI

AT_GRAB_HEIGHT = [
    "v1_contact_open", "v1_closed", "v2_closed", "v2_released", "v3_open", "v3_closed",
]


@pytest.fixture
def detector():
    return GripperDetector(COLLAR_ROI, COLLAR_REF_ROI)


@pytest.mark.parametrize("name", AT_GRAB_HEIGHT)
def test_state_at_grab_height(detector, frames, labels, name):
    assert detector.measure(frames[name]).state.value == labels[name]["gripper"]


def test_margin_between_states(detector, frames, labels):
    ratios = {n: detector.measure(frames[n]).ratio for n in AT_GRAB_HEIGHT}
    open_min = min(r for n, r in ratios.items() if labels[n]["gripper"] == "open")
    closed_max = max(r for n, r in ratios.items() if labels[n]["gripper"] == "closed")
    assert open_min - closed_max > 0.15


def test_ambiguous_ratio_is_unknown(detector):
    frame = np.full((400, 300), 100.0)
    frame[300:340, :] = 65.0  # COLLAR_ROI rows for a 400-row frame
    assert detector.measure(frame).state is GripperState.UNKNOWN


def test_dark_frame_is_unknown(detector):
    assert detector.measure(np.zeros((400, 300))).state is GripperState.UNKNOWN
