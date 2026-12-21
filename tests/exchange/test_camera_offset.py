"""Camera offset and registration against real cam-LL frames (2026-12-18/21).

``knocked_1221_1340``: the camera was knocked about 10 px sideways while the light was
adjusted on 2026-12-21 (no motor moved; the dock, the pin on the grabber and the bore
rim all shifted by the same amount). ``dim_1221_1118``: the same pose before, in light
about 0.4x the calibration frame. ``ok_1218_grabber29``: calibration-era frame with the
grabber collar right next to the rim region (an earlier, wider region mis-matched on it).
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from lightfall_endstation_7011.exchange.vision import llcam
from lightfall_endstation_7011.exchange.vision_service import (
    GuardSpec,
    VisionStore,
    analyse,
    camera_offset_reading,
    classify_guard,
)

from .fakes import parked_state

FIX = Path(__file__).parent / "fixtures" / "camoffset"
MAN = json.loads((FIX / "manifest.json").read_text())


@lru_cache(maxsize=None)
def frame(name: str) -> np.ndarray:
    x0, y0, x1, y1 = MAN["window"]
    canvas = np.zeros(tuple(MAN["frame_shape"]), np.float32)
    canvas[y0:y1, x0:x1] = np.asarray(Image.open(FIX / f"{name}.png"), np.float32)
    canvas.flags.writeable = False
    return canvas


@pytest.fixture(scope="module")
def ref():
    r = llcam.load_camera_ref()
    assert r is not None, "packaged camera reference patch missing"
    return r


def test_calibration_era_frame_reads_zero_next_to_the_grabber_collar(ref):
    o = llcam.camera_offset(ref, frame("ok_1218_grabber29"))
    assert o.reliable, o.why
    assert abs(o.dx) < 0.6 and abs(o.dy) < 0.6


def test_knocked_camera_is_measured(ref):
    o = llcam.camera_offset(ref, frame("knocked_1221_1340"))
    assert o.reliable, o.why
    assert o.dx == pytest.approx(-10.4, abs=0.6)
    assert o.dy == pytest.approx(0.5, abs=0.6)
    for pdx, pdy, _ in o.parts:  # both halves see the same shift
        assert pdx == pytest.approx(o.dx, abs=1.0) and pdy == pytest.approx(o.dy, abs=1.0)


def test_dim_light_is_flagged_not_trusted(ref):
    o = llcam.camera_offset(ref, frame("dim_1221_1118"))
    assert not o.reliable and o.why
    assert o.lighting_ratio is not None and o.lighting_ratio < 0.5


@pytest.mark.parametrize("dx,dy", [(7, -4), (-12, 3), (0, 9)])
def test_synthetic_shift_is_recovered(ref, dx, dy):
    img = np.roll(np.roll(frame("ok_1218_grabber29"), dy, axis=0), dx, axis=1)
    o = llcam.camera_offset(ref, img)
    assert o.reliable
    assert o.dx == pytest.approx(dx, abs=0.6) and o.dy == pytest.approx(dy, abs=0.6)


@pytest.mark.parametrize("gain", [0.4, 2.0])
def test_brighter_or_dimmer_light_does_not_move_it(ref, gain):
    img = np.clip(frame("ok_1218_grabber29") * gain, 0, 255)
    o = llcam.camera_offset(ref, img)
    assert abs(o.dx) < 0.8 and abs(o.dy) < 0.8


def test_registration_restores_the_hole2_template(ref):
    img = frame("knocked_1221_1340")
    tmpl = np.asarray(MAN["template_face_a_hole2"])
    raw = llcam.align(tmpl, img)
    assert raw.correction_mm < -0.4  # the knock alone reads as half a millimetre
    o = llcam.camera_offset(ref, img)
    fixed = llcam.align(tmpl, llcam.register(img, o.dx, o.dy))
    assert fixed.trusted and abs(fixed.correction_mm) < 0.03


def _store(prev=None):
    s = VisionStore(path=None)  # type: ignore[arg-type]
    s.camera_offset = prev
    return s


def test_unreliable_match_falls_back_to_the_last_reliable_offset(ref):
    out, (dx, dy) = camera_offset_reading(frame("dim_1221_1118"), ref,
                                          _store({"dx": -10.0, "dy": 0.4, "t": 0}))
    assert out["source"] == "last_reliable" and (dx, dy) == (-10.0, 0.4)
    assert "problems" not in out and out["why"]
    out, (dx, dy) = camera_offset_reading(frame("dim_1221_1118"), ref, _store())
    assert out["source"] == "none" and (dx, dy) == (0.0, 0.0)


def test_a_jump_between_reliable_offsets_is_a_camera_problem(ref):
    store = _store({"dx": 0.0, "dy": 0.0, "t": 0})
    out, applied = camera_offset_reading(frame("knocked_1221_1340"), ref, store)
    assert out["source"] == "pending" and any("shifted" in p for p in out["problems"])
    assert applied == (0.0, 0.0)  # not applied on one frame
    # the next frame confirms it: applied and stored, no second alarm
    out, applied = camera_offset_reading(frame("knocked_1221_1340"), ref, store)
    assert out["source"] == "measured" and out.get("updated") and "problems" not in out
    assert applied[0] == pytest.approx(-10.4, abs=0.6)
    out, _ = camera_offset_reading(frame("knocked_1221_1340"), ref,
                                   _store({"dx": -10.2, "dy": 0.4, "t": 0}))
    assert "problems" not in out


def test_offset_beyond_compensation_is_a_problem(ref):
    img = np.roll(frame("ok_1218_grabber29"), -28, axis=1)
    g = llcam.LLCamGeometry(cam_max_compensation_px=20.0)
    out, _ = camera_offset_reading(img, ref, _store(), g)
    assert any("beyond" in p for p in out["problems"])


def test_offset_problem_stops_a_guarded_queue(ref):
    img = frame("knocked_1221_1340")
    out, (dx, dy) = camera_offset_reading(img, ref, _store({"dx": 0.0, "dy": 0.0, "t": 0}))
    obs = analyse(llcam.register(img, dx, dy), parked_state(ll_z=133.144, ll_rot=-268.061),
                  _store(), offset=out)
    assert obs["camera"]["ok"] is False
    kind, _ = classify_guard(obs, GuardSpec())
    assert kind == "camera_moved"
    # the same frame with the offset already known is fine
    out, (dx, dy) = camera_offset_reading(img, ref, _store({"dx": -10.3, "dy": 0.5, "t": 0}))
    obs = analyse(llcam.register(img, dx, dy), parked_state(ll_z=133.144, ll_rot=-268.061),
                  _store(), offset=out)
    assert obs["camera"]["ok"] is True and obs["camera"]["offset"]["source"] == "held"


def test_one_noisy_frame_does_not_move_the_registration(ref):
    store = _store({"dx": 0.0, "dy": 0.0, "t": 0})
    noisy = np.roll(frame("ok_1218_grabber29"), -2, axis=1)  # a one-frame 2 px outlier
    out, applied = camera_offset_reading(noisy, ref, store)
    assert out["source"] == "pending" and applied == (0.0, 0.0) and "problems" not in out
    out, applied = camera_offset_reading(frame("ok_1218_grabber29"), ref, store)
    assert out["source"] == "held" and applied == (0.0, 0.0)
    assert store.camera_offset_pending is None
