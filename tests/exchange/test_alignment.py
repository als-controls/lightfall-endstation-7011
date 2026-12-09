"""Slot alignment and image-scale calibration on the recorded LL Z jogs."""
import pytest

from lightfall_endstation_7011.exchange.vision import SlotTemplate, alignment_offset, fit_scale
from lightfall_endstation_7011.exchange.vision.profile import edge_profile, profile_shift

from .conftest import FACE_BAND_ROI

JOG_FRAMES = ["v2_z146.0", "v2_z145.0", "v2_z144.8", "v2_z144.6"]


@pytest.fixture(scope="module")
def calibration(frames, labels):
    ref = edge_profile(frames[JOG_FRAMES[0]], FACE_BAND_ROI, "x")
    shifts = [
        profile_shift(ref, edge_profile(frames[n], FACE_BAND_ROI, "x")).shift_px
        for n in JOG_FRAMES
    ]
    return fit_scale([labels[n]["ll_z"] for n in JOG_FRAMES], shifts)


def test_scale_from_jogs(calibration):
    # ≈18.5 px/mm native; decreasing LL Z moves the holder right (+x).
    assert -10.0 < calibration.px_per_mm < -8.5
    assert calibration.residual_px < 0.3


@pytest.mark.parametrize("name", JOG_FRAMES)
def test_correction_matches_motor_move(frames, labels, calibration, name):
    template = SlotTemplate.teach("pos2", frames["v2_z144.6"], FACE_BAND_ROI)
    reading = alignment_offset(template, frames[name], calibration)
    expected = 144.6 - labels[name]["ll_z"]
    assert reading.trusted
    assert reading.correction_mm == pytest.approx(expected, abs=0.05)


def test_raised_grabber_does_not_disturb_alignment(frames, calibration):
    template = SlotTemplate.teach("pos2", frames["v3_pos2"], FACE_BAND_ROI)
    reading = alignment_offset(template, frames["v3_open"], calibration)
    assert reading.trusted
    assert abs(reading.correction_mm) < 0.02


@pytest.mark.parametrize("taught,shown", [("v3_pos1", "v3_pos2"), ("v3_pos2", "v3_pos1")])
def test_wrong_slot_is_not_trusted(frames, calibration, taught, shown):
    template = SlotTemplate.teach("taught", frames[taught], FACE_BAND_ROI)
    reading = alignment_offset(template, frames[shown], calibration)
    assert not reading.trusted
    assert reading.score < 0.5


def test_fit_scale_validation():
    with pytest.raises(ValueError):
        fit_scale([1.0], [2.0])
    with pytest.raises(ValueError):
        fit_scale([1.0, 1.0], [2.0, 3.0])
