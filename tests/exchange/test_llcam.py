"""cam-LL measurements against labelled frames from the 2026-12-17 hole 1 grab.

Fixtures are deskewed crops (``fixtures/llcam``); ``manifest.json`` holds what the
operator confirmed or the journal recorded for each frame. These tests pin the numbers
the guidance relies on; if a threshold has to move, the frames say why.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from lightfall_endstation_7011.exchange.vision import llcam

FIX = Path(__file__).parent / "fixtures" / "llcam"
MANIFEST = json.loads((FIX / "manifest.json").read_text())
LABELS = MANIFEST["frames"]


@lru_cache(maxsize=None)
def frame(name: str) -> np.ndarray:
    x0, y0, x1, y1 = MANIFEST["window"]
    canvas = np.zeros(tuple(MANIFEST["frame_shape"]), np.float32)
    canvas[y0:y1, x0:x1] = np.asarray(Image.open(FIX / f"{name}.jpg"), np.float32)
    canvas.flags.writeable = False
    return canvas


def edge(name):
    return llcam.dock_edge(frame(name))


# --- dock -----------------------------------------------------------------------------


def test_dock_rest_position_and_presence():
    rest = edge("c_park")
    assert rest.y == pytest.approx(844.32, abs=0.3)
    assert rest.over_axis is True
    gone = edge("c_0600")
    assert gone.y is None and gone.over_axis is False
    assert edge("c_1065").over_axis is False  # dock end past the axis: clear above it
    for n in ("a3_3035", "e3_1960", "e3_0915"):
        assert edge(n).over_axis is True


def _defl(name, base):
    b = frame(base)
    return llcam.deflection(llcam.dock_edge(b).y, llcam.static_profile(b), frame(name))


@pytest.mark.parametrize("name,lo,hi", [
    ("a3_2955", 0.08, 0.15),   # post pressing the peg since the manual move
    ("g3_3035", 0.20, 0.30),   # gripper closed: dock pushed up
    ("e3_1960", -0.15, -0.07),  # dragged down while the pin slides
    ("e3_0915", -0.05, 0.02),  # pin free: back at rest
    ("c_park", -0.01, 0.01),
])
def test_deflection_against_parked_baseline(name, lo, hi):
    d = _defl(name, "c_park")
    assert d.valid and lo <= d.up_mm <= hi


def test_deflection_flags_the_wrong_angle_collision():
    # previous session, other face angle, so its own parked-far baseline
    assert abs(_defl("a2_2755", "base2_23").up_mm) < 0.03
    hit = _defl("a2_2775", "base2_23")
    assert LABELS["a2_2775"]["deflected"] and 0.12 <= hit.up_mm <= 0.19


def test_camera_check_catches_a_moved_camera():
    ref = llcam.static_profile(frame("c_park"))
    assert llcam.camera_check(ref, frame("e3_1960")).ok
    moved = np.roll(frame("e3_1960"), 6, axis=0)
    assert not llcam.camera_check(ref, moved).ok


# --- gripper / grabber ----------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(LABELS))
def test_gripper_state_never_contradicts_the_label(name):
    lab = LABELS[name]
    r = llcam.prong(frame(name), lab["grabber_z"], edge(name).y)
    if r.state in ("open", "closed"):
        assert r.state == lab["gripper"]
    else:
        assert r.state == "not_visible" and lab["grabber_z"] < 15  # out of the bore view


@pytest.mark.parametrize("name", ["a3_2955", "a3_3035", "a2_2755", "e3_2635", "e3_1960",
                                  "e3_1485"])
def test_gripper_state_is_read_where_the_grabber_is_in_view(name):
    lab = LABELS[name]
    assert llcam.prong(frame(name), lab["grabber_z"], edge(name).y).state == lab["gripper"]


@pytest.mark.parametrize("name", sorted(LABELS))
def test_grabber_height_from_image_is_right_or_absent(name):
    lab = LABELS[name]
    r = llcam.prong(frame(name), lab["grabber_z"], edge(name).y)
    if r.z_from_image is not None:
        assert r.z_from_image == pytest.approx(lab["grabber_z"], abs=0.25)


def test_grabber_height_reported_across_the_travel():
    seen = [n for n in ("a3_2955", "a2_2755", "e3_2635", "e3_1960", "e3_1485")
            if llcam.prong(frame(n), LABELS[n]["grabber_z"], edge(n).y).z_from_image]
    assert len(seen) == 5


# --- peg ------------------------------------------------------------------------------


def peg(name):
    return llcam.peg(frame(name), edge(name).y)


def test_seating_shows_as_the_flange_rim_being_covered():
    assert not LABELS["a3_2955"]["seated"] and peg("a3_2955").rim_px >= 14
    assert LABELS["a3_3035"]["seated"] and peg("a3_3035").rim_px <= 8
    # the wrong-angle approach never got round the flange: rim fully visible at contact
    assert peg("a2_2775").rim_px >= 14


@pytest.mark.parametrize("name,lo,hi", [
    ("e3_2985", 0.0, 0.2),   # slack only
    ("e3_2635", 2.5, 3.5),
    ("e3_1960", 8.5, 11.5),
])
def test_pin_out_tracks_extraction(name, lo, hi):
    p = peg(name)
    assert not p.released and lo <= p.pin_out_mm <= hi


def test_release_matches_the_operator():
    assert LABELS["e3_1010"]["peg"] == "extracting" and not peg("e3_1010").released
    p = peg("e3_0915")
    assert LABELS["e3_0915"]["peg"] == "released" and p.released
    assert 0.6 <= p.tip_gap_mm <= 1.3  # the last 0.95 mm step
    parked = peg("c_park")
    assert parked.released and 5.0 <= parked.tip_gap_mm <= 7.0


# --- alignment ------------------------------------------------------------------------


def test_alignment_holds_at_the_same_ll_z_and_refuses_far_offsets():
    tmpl = llcam.align_profile(frame("c_park"))
    for n in ("a3_3035", "e3_1960", "e3_0915", "g3_3035"):
        a = llcam.align(tmpl, frame(n))
        assert a.trusted and abs(a.correction_mm) < 0.01
    far = llcam.align(tmpl, frame("c_1135"))  # 7 mm away: dock half out of view
    assert not far.trusted


# --- frames ---------------------------------------------------------------------------


def test_prepare_checks_size_and_deskews():
    with pytest.raises(ValueError):
        llcam.prepare(np.zeros((100, 100), np.uint8))
    raw = np.zeros((1536, 2304), np.uint8)
    raw[:, 1150] = 255  # a vertical line through the rotation centre
    out = llcam.prepare(raw)
    assert out.dtype == np.float32 and out.shape == (1536, 2304)
    top, bottom = out[400].argmax(), out[1400].argmax()
    assert top != bottom  # rotated, so the line is no longer vertical


# --- camera pose (2026-12-18) -----------------------------------------------------------


def _warp(img: np.ndarray, angle_deg: float = 0.0, scale: float = 1.0) -> np.ndarray:
    """Roll (+ = counter-clockwise on screen) and zoom the frame about the deskew centre."""
    import cv2

    m = cv2.getRotationMatrix2D(llcam.GEOMETRY.deskew_center, angle_deg, scale)
    return cv2.warpAffine(np.ascontiguousarray(img), m, img.shape[::-1],
                          flags=cv2.INTER_CUBIC)


DOCK_FACE_IN_VIEW = [n for n in LABELS if n not in ("c_0600", "c_1065", "c_1135")]


@pytest.mark.parametrize("name", DOCK_FACE_IN_VIEW)
def test_notch_period_is_the_hole_pitch_at_calibrated_zoom(name):
    pose = llcam.camera_pose(frame(name))
    assert pose.notch.valid
    assert abs(pose.zoom - 1.0) <= llcam.GEOMETRY.max_zoom_change
    assert pose.px_per_mm_dock == pytest.approx(19.88, abs=0.05)  # vs 19.96 configured


@pytest.mark.parametrize("name", ["c_0600", "c_1065"])
def test_no_zoom_or_roll_reading_without_the_dock(name):
    pose = llcam.camera_pose(frame(name))
    assert pose.zoom is None and pose.zoom_ok is None


def test_dock_edge_line_is_straight_and_level_after_deskew():
    line = llcam.dock_edge_line(frame("c_park"))
    assert line.valid and line.rms_px < 0.4 and line.n >= 60
    assert 0.1 < line.slope_deg < 0.35
    assert line.y_axis == pytest.approx(edge("c_park").y, abs=3.0)


def test_a_zoomed_camera_is_detected():
    base = llcam.camera_pose(frame("c_park")).zoom
    zoomed = llcam.camera_pose(_warp(frame("c_park"), scale=1.01)).zoom
    assert zoomed / base == pytest.approx(1.01, abs=0.002)
    assert not llcam.camera_pose(_warp(frame("c_park"), scale=1.01)).zoom_ok


@pytest.mark.parametrize("roll", [0.05, -0.1, 0.2])
def test_a_rolled_camera_changes_the_edge_slope_by_the_roll(roll):
    base = llcam.dock_edge_line(frame("c_park")).slope_deg
    rolled = llcam.dock_edge_line(_warp(frame("c_park"), angle_deg=roll)).slope_deg
    # cv2 positive angle = counter-clockwise on screen = the line's slope decreases.
    # ±0.015° from which points the outlier rejection keeps; the alarm is at 0.05°.
    assert rolled - base == pytest.approx(-roll, abs=0.02)


def test_raw_and_deskewed_coordinates_round_trip():
    for x, y in [(1800.0, 400.0), (300.0, 1300.0), (1150.0, 900.0)]:
        xr, yr = llcam.to_raw(*llcam.to_deskewed(x, y))
        assert (xr, yr) == pytest.approx((x, y), abs=1e-9)


def test_to_deskewed_matches_prepare():
    raw = np.zeros((1536, 2304), np.uint8)
    raw[395:406, 1795:1806] = 255
    d = llcam.prepare(raw)
    yy, xx = np.mgrid[:d.shape[0], :d.shape[1]]
    w = d.sum()
    got = ((d * xx).sum() / w, (d * yy).sum() / w)
    assert got == pytest.approx(llcam.to_deskewed(1800.0, 400.0), abs=0.1)


def _raw_from_fixture(name: str) -> np.ndarray:
    """Undo the deskew so a fixture looks like a camera frame again (RGB)."""
    import cv2

    g = llcam.GEOMETRY
    m = cv2.getRotationMatrix2D(g.deskew_center, -g.deskew_deg, 1.0)
    raw = cv2.warpAffine(np.ascontiguousarray(frame(name)), m, frame(name).shape[::-1],
                         flags=cv2.INTER_CUBIC)
    return np.repeat(np.clip(raw, 0, 255).astype(np.uint8)[..., None], 3, axis=2)


def test_overlay_marks_the_windows_and_the_measured_features():
    from lightfall_endstation_7011.exchange.vision.overlay import build_overlay

    lab = LABELS["c_park"]
    ov = build_overlay(_raw_from_fixture("c_park"),
                       {"ll_z": lab["ll_z"], "ll_rot": lab["ll_rot"], "grabber_z": 4.02})
    labels = [s.label for s in ov.shapes]
    assert "dock band" in labels and "notches (zoom)" in labels
    underside = next(s for s in ov.shapes if s.label.startswith("underside +")
                     or s.label.startswith("underside -"))
    # drawn in raw coordinates: the deskewed level line is tilted by the deskew angle
    (x0, y0), (x1, y1) = underside.points
    tilt = np.degrees(np.arctan2(y1 - y0, x1 - x0))
    assert tilt == pytest.approx(llcam.GEOMETRY.deskew_deg + 0.23, abs=0.1)
    edge_pt = next(s for s in ov.shapes if s.kind == "point")
    xd, yd = llcam.to_deskewed(*edge_pt.points[0])
    assert yd == pytest.approx(edge("c_park").y, abs=1.0)  # round trip through raw
    assert ov.ok is True and any(t.startswith("zoom +") or t.startswith("zoom -")
                                 for t in ov.text)
