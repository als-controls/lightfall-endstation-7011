"""Vision service, guards and their wiring into the commissioning session."""
from __future__ import annotations

import asyncio
import io
import json
from dataclasses import replace

import numpy as np
import pytest
from PIL import Image

from lightfall_endstation_7011.exchange.commissioning import CommissioningSession, SequenceItem
from lightfall_endstation_7011.exchange.interlocks import AxisMove
from lightfall_endstation_7011.exchange.journal import Journal
from lightfall_endstation_7011.exchange.vision_service import (
    GuardSpec,
    QueueGuard,
    VisionService,
    camera_reading,
    check_guard,
    summary_line,
)

from .fakes import FakeIO, ScriptedOperator, parked_state
from .test_llcam import LABELS, frame


def _state(name, **flags):
    lab = LABELS[name]
    s = parked_state(grabber_z=lab["grabber_z"], ll_z=lab["ll_z"], ll_rot=lab["ll_rot"])
    return replace(s, flags={**s.flags, "gripper_open_cmd": lab["gripper"] == "open", **flags})


class FixtureCamera:
    """Serves fixture frames by name; the service's preparer decodes them as-is."""

    def __init__(self, *names):
        self.queue = list(names)

    def grab_jpeg(self) -> bytes:
        name = self.queue.pop(0)
        buf = io.BytesIO()
        Image.fromarray(frame(name).astype(np.uint8)).save(buf, "PNG")
        return buf.getvalue()


def _decode(data: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(data)), np.float32)


def _service(tmp_path, *names):
    return VisionService(FixtureCamera(*names), tmp_path, preparer=_decode)


def test_baseline_needs_a_parked_grabber_and_is_per_pose(tmp_path):
    svc = _service(tmp_path, "c_park")
    with pytest.raises(ValueError, match="parked"):
        svc.set_baseline(_state("a3_3035", grabber_parked=False))
    b = svc.set_baseline(_state("c_park"))
    assert b["dock_y"] == pytest.approx(844.32, abs=0.3)
    reloaded = VisionService(FixtureCamera(), tmp_path, preparer=_decode)
    assert reloaded.store.baseline_for(_state("a3_3035").positions) is not None
    other_pose = _state("a3_3035").positions | {"ll_rot": -270.0}
    assert reloaded.store.baseline_for(other_pose) is None


def test_observation_reads_the_grip_and_is_saved(tmp_path):
    svc = _service(tmp_path, "c_park", "g3_3035")
    svc.set_baseline(_state("c_park"))
    obs = svc.observe(_state("g3_3035"), label="grip")
    assert obs["gripper"]["state"] == "closed" and obs["gripper"]["agrees_with_command"]
    assert 0.20 <= obs["dock"]["deflection_mm"] <= 0.30 and obs["dock"]["camera_ok"]
    assert obs["peg"]["seated"]
    saved = (tmp_path / "observations.jsonl").read_text().splitlines()
    assert json.loads(saved[-1])["label"] == "grip"
    assert list((tmp_path / "frames").rglob("*grip.jpg"))


def test_observation_flags_gripper_disagreeing_with_command(tmp_path):
    svc = _service(tmp_path, "a3_2955")
    obs = svc.observe(_state("a3_2955", gripper_open_cmd=False))  # commanded closed
    assert obs["gripper"]["agrees_with_command"] is False
    assert any("commanded closed" in w for w in obs["warnings"])
    assert any("no dock baseline" in w for w in obs["warnings"])


def test_alignment_templates_apply_at_their_rotation(tmp_path):
    svc = _service(tmp_path, "e3_2635", "c_1135", "e3_1960")
    svc.teach_template("face_a.hole1", _state("e3_2635"))
    far = svc.observe(_state("c_1135"))["align"]["face_a.hole1"]
    assert not far["trusted"]
    near = svc.observe(_state("e3_1960"))["align"]["face_a.hole1"]
    assert near["trusted"] and abs(near["correction_mm"]) < 0.01


def test_summary_line():
    assert "unavailable" in summary_line({"error": "timeout"})
    line = summary_line({"dock": {"edge_y": 844.0, "deflection_mm": 0.25},
                         "gripper": {"state": "closed"}, "peg": {"rim_px": 5, "seated": True}})
    assert "dock +0.250 mm" in line and "gripper closed" in line and "seated?" in line


# --- guards ---------------------------------------------------------------------------


def _obs(d=None, **extra):
    o = {"dock": {"edge_y": 844.0, "camera_ok": True}}
    if d is not None:
        o["dock"]["deflection_mm"] = d
    o.update(extra)
    return o


@pytest.mark.parametrize("obs,prev,spec,expect", [
    (_obs(0.10), None, GuardSpec(), None),
    (_obs(0.40), None, GuardSpec(), "beyond"),
    (_obs(0.20), _obs(0.10), GuardSpec(), "changed +0.100"),
    (_obs(0.20), _obs(0.15), GuardSpec(), None),
    (_obs(0.17), _obs(0.38), GuardSpec(max_deflection_step_mm=0.2), None),  # relaxing
    (_obs(-0.15), _obs(0.20), GuardSpec(max_deflection_step_mm=0.2), None),  # slack
    (_obs(-0.25), _obs(-0.10), GuardSpec(), "further from its baseline"),  # drag
    (_obs(0.0, grabber={"error_mm": 0.6}), None, GuardSpec(), "from its readback"),
    (_obs(0.0, peg={"seated": True}), None, GuardSpec(stop_when=("seated",)), "reached: seated"),
    (_obs(0.0, peg={"released": True}), None, GuardSpec(stop_when=("seated",)), None),
    ({"error": "timeout"}, None, GuardSpec(), "camera unavailable"),
    ({"error": "timeout"}, None, GuardSpec(require_camera=False), None),
    ({"dock": {"edge_y": 844, "deflection_mm": 0.0, "camera_ok": False}}, None, GuardSpec(),
     "camera check failed"),
])
def test_check_guard(obs, prev, spec, expect):
    reason = check_guard(obs, spec, prev)
    assert (reason is None) if expect is None else (expect in reason)


def test_guard_spec_rejects_unknown_fields():
    with pytest.raises(ValueError):
        GuardSpec.from_args({"max_deflection": 1})
    with pytest.raises(ValueError):
        GuardSpec.from_args({"stop_when": ["teleported"]})
    assert GuardSpec.from_args({"stop_when": ["released"]}).stop_when == ("released",)


# --- session wiring -------------------------------------------------------------------


class ScriptedVision:
    """Stands in for VisionService: returns the next scripted observation."""

    def __init__(self, observations):
        self.observations = list(observations)
        self.labels = []

    def observe(self, state, label="observe", gripper_cmd_open=None):
        self.labels.append(label)
        nxt = self.observations.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


async def _direct(fn, *args):
    return fn(*args)


def _session(tmp_path, vision, answers):
    s = CommissioningSession(FakeIO(), ScriptedOperator(answers), Journal(tmp_path / "j.jsonl"),
                             run_blocking=_direct, vision=vision)
    assert asyncio.run(s.preflight())["passed"]
    return s


def test_every_executed_action_is_observed_and_shown_to_the_operator(tmp_path):
    vision = ScriptedVision([_obs(0.12, gripper={"state": "open"})])
    s = _session(tmp_path, vision, [("approved", ""), ("ok", "")])
    out = asyncio.run(s.propose("align_slot", AxisMove("ll_z", 144.0), "x"))
    assert out["vision"]["dock"]["deflection_mm"] == 0.12
    outcome_dialog = s.approver.asked[1]
    assert any(line.startswith("Camera: dock +0.120 mm") for line in outcome_dialog.lines)
    assert s.journal.entries()[-1]["vision"]["dock"]["deflection_mm"] == 0.12
    assert vision.labels == ["align_slot_ll_z_144"]


def test_camera_failure_does_not_lose_the_move(tmp_path):
    s = _session(tmp_path, ScriptedVision([RuntimeError("BCS down")]),
                 [("approved", ""), ("ok", "")])
    out = asyncio.run(s.propose("align_slot", AxisMove("ll_z", 144.0), "x"))
    assert out["outcome"] == "ok" and out["vision"] == {"error": "BCS down"}


def test_guarded_queue_stops_when_seated(tmp_path):
    vision = ScriptedVision([
        _obs(0.0, peg={"rim_px": 15}),                   # before the queue
        _obs(0.02, peg={"rim_px": 15}),
        _obs(0.04, peg={"rim_px": 6, "seated": True}),   # seated after the 2nd move
    ])
    s = _session(tmp_path, vision, [("approved", ""), ("ok", "")] * 3)
    items = [SequenceItem("align_slot", AxisMove("ll_z", t), "x") for t in (144.0, 143.0, 142.0)]
    out = asyncio.run(s.propose_sequence(items, guard=QueueGuard(GuardSpec(stop_when=("seated",)))))
    assert out["stop_reason"] == "guard: reached: seated" and out["stopped_at"] == 2
    assert vision.labels[0] == "sequence_start"


def test_guarded_queue_stops_on_a_sudden_deflection_from_the_first_move(tmp_path):
    vision = ScriptedVision([_obs(0.0), _obs(0.15)])  # before, after move 1: new contact
    s = _session(tmp_path, vision, [("approved", ""), ("ok", "")])
    items = [SequenceItem("align_slot", AxisMove("ll_z", t), "x") for t in (144.0, 143.0)]
    out = asyncio.run(s.propose_sequence(items, guard=QueueGuard(GuardSpec())))
    assert out["stopped_at"] == 1 and "changed +0.150" in out["stop_reason"]


# --- rotation reference -------------------------------------------------------------


def test_rotation_reference_reads_the_dock_edge_against_the_good_angle(tmp_path):
    from lightfall_endstation_7011.exchange.vision_service import ROTATION_NOISE_PX

    svc = _service(tmp_path, "c_park", "c_park", "base2_23")
    with pytest.raises(ValueError, match="parked"):
        svc.teach_rotation_ref("face_a", _state("a3_3035"))
    ref = svc.teach_rotation_ref("face_a", _state("c_park"))
    assert ref["ll_rot"] == pytest.approx(-268.06)
    on = svc.observe(_state("c_park"))["rotation"]
    assert on["within_noise"] and abs(on["dy_px"]) <= ROTATION_NOISE_PX
    assert on["est_offset_deg"] == 0.0
    # base2_23 was taken on the -270 side with the grabber well below the dock: treat it
    # as parked for this reading. The edge sits lower (dy > 0) -> negative offset.
    off_state = replace(_state("base2_23"), positions={
        **_state("base2_23").positions, "grabber_z": 4.02})
    off = svc.observe(off_state)["rotation"]
    assert off["dy_px"] > 1.5 and not off["within_noise"]
    assert off["est_offset_deg"] < 0 and off["suggest_ll_rot"] > -270.0
    assert off["provisional"]
    reloaded = VisionService(FixtureCamera(), tmp_path, preparer=_decode)
    assert "face_a" in reloaded.store.rotation_refs


def test_rotation_reading_only_when_parked_and_over_the_axis():
    from lightfall_endstation_7011.exchange.vision_service import RotationRef, rotation_reading

    refs = {"face_a": RotationRef("face_a", 843.0, -268.06, 120.5, 0.0)}
    pos = {"grabber_z": 4.02, "ll_rot": -268.06, "ll_z": 120.5}
    assert rotation_reading(843.1, True, pos, refs) is not None
    assert rotation_reading(843.1, True, pos | {"grabber_z": 12.0}, refs) is None
    assert rotation_reading(843.1, False, pos, refs) is None
    assert rotation_reading(None, True, pos, refs) is None
    assert rotation_reading(843.1, True, pos | {"ll_rot": -180.0}, refs) is None  # other face
    # readback offset does not matter, only the image: a 3 deg readback change with the
    # edge at the reference height reads as "on"
    r = rotation_reading(843.1, True, pos | {"ll_rot": -265.06}, refs)
    assert r["within_noise"] and r["readback_delta_deg"] == pytest.approx(3.0)
    # beyond the calibrated range: no estimate, a note to sweep
    far = rotation_reading(843.0 - 3.0, True, pos, refs)
    assert "est_offset_deg" not in far and "sweep" in far["note"]
    # face A curve from the 2026-12-17/18 sweeps: +1.33 px at -0.714 deg
    mid = rotation_reading(843.0 + 1.33, True, pos, refs)
    assert mid["est_offset_deg"] == pytest.approx(-0.71, abs=0.01)
    assert mid["suggest_ll_rot"] == pytest.approx(-267.35, abs=0.01)
    # positive offsets are calibrated now too
    pos_side = rotation_reading(843.0 - 0.62, True, pos, refs)
    assert pos_side["est_offset_deg"] == pytest.approx(0.29, abs=0.01)


def test_rotation_reading_uses_the_reference_of_this_hole():
    from lightfall_endstation_7011.exchange.vision_service import RotationRef, rotation_reading

    refs = {"face_a": RotationRef("face_a", 842.79, -268.06, 120.544, 0.0),
            "face_a.hole2": RotationRef("face_a.hole2", 844.71, -268.487, 133.144, 1.0)}
    at1 = {"grabber_z": 4.02, "ll_rot": -268.487, "ll_z": 120.6}
    at2 = at1 | {"ll_z": 133.1}
    # hole 2's reference is closer in angle, but hole 1's is the one at this LL Z
    r1 = rotation_reading(843.25, True, at1, refs)
    assert r1["face"] == "face_a" and r1["dy_px"] == pytest.approx(0.46)
    r2 = rotation_reading(844.70, True, at2, refs)
    assert r2["face"] == "face_a.hole2" and r2["within_noise"]
    assert r2["est_offset_deg"] == 0.0  # curve looked up by face ("face_a")
    # between the holes: no reference applies, no estimate, a note to teach one
    mid = rotation_reading(844.0, True, at1 | {"ll_z": 127.0}, refs)
    assert mid["ref_ll_z_mismatch"] and "est_offset_deg" not in mid
    assert "teach a reference" in mid["note"]


@pytest.mark.parametrize("prev,new,growth", [
    (0.10, 0.25, 0.15),    # pushed further up
    (0.38, 0.17, 0.0),     # relaxing toward the baseline (retract, 2026-12-18)
    (-0.05, -0.20, 0.15),  # dragged further down (stuck pin)
    (0.20, -0.15, 0.15),   # across zero: only the part beyond zero
    (0.0, -0.08, 0.08),
])
def test_deflection_growth(prev, new, growth):
    from lightfall_endstation_7011.exchange.vision_service import deflection_growth

    assert deflection_growth(prev, new) == pytest.approx(growth)


def test_hole_templates_survive_a_readback_offset(tmp_path):
    svc = _service(tmp_path, "e3_2635", "e3_1960")
    svc.teach_template("face_a.hole1", _state("e3_2635"))
    shifted = replace(_state("e3_1960"), positions={
        **_state("e3_1960").positions, "ll_rot": -266.06})
    near = svc.observe(shifted)["align"]["face_a.hole1"]
    assert near["trusted"] and near["readback_rot_delta_deg"] == pytest.approx(2.0)


def test_summary_line_shows_rotation():
    line = summary_line({"dock": {"edge_y": 845.0},
                         "rotation": {"face": "face_a", "dy_px": 2.0, "est_offset_deg": -0.5}})
    assert "rotation edge +2.0 px vs face_a ref (≈-0.50°)" in line


# --- camera pose ----------------------------------------------------------------------


class ArrayCamera:
    """Serves prepared (deskewed) arrays directly."""

    def __init__(self, *frames):
        self.queue = list(frames)

    def grab_jpeg(self):
        return self.queue.pop(0)


def test_baselines_store_the_camera_pose_and_a_rolled_camera_fails_the_check(tmp_path):
    from .test_llcam import _warp, frame

    good = frame("c_park")
    svc = VisionService(ArrayCamera(good, good, _warp(good, angle_deg=0.1),
                                    _warp(good, scale=1.01)), tmp_path,
                        preparer=lambda a: a)
    b = svc.set_baseline(_state("c_park"))
    assert b["edge_slope_deg"] is not None and b["notch_period_px"] is not None
    ok = svc.observe(_state("c_park"))
    assert ok["camera"]["ok"] is True and ok["dock"]["camera_ok"] is True
    assert ok["camera"]["roll_change_deg"] == pytest.approx(0.0, abs=1e-6)
    rolled = svc.observe(_state("c_park"))
    assert rolled["camera"]["ok"] is False and "roll" in rolled["camera"]["problems"][0]
    assert rolled["dock"]["camera_ok"] is False
    assert "camera pose changed" in check_guard(rolled, GuardSpec())
    assert "CAMERA POSE CHANGED" in summary_line(rolled)
    zoomed = svc.observe(_state("c_park"))
    assert zoomed["camera"]["ok"] is False and any("zoom" in p for p in
                                                   zoomed["camera"]["problems"])


def test_roll_is_only_compared_with_the_grabber_parked(tmp_path):
    from .test_llcam import _warp, frame

    good = frame("c_park")
    svc = VisionService(ArrayCamera(good, _warp(good, angle_deg=0.1)), tmp_path,
                        preparer=lambda a: a)
    svc.set_baseline(_state("c_park"))
    up = replace(_state("c_park"), positions={**_state("c_park").positions, "grabber_z": 20.0})
    obs = svc.observe(up)
    assert "roll_change_deg" not in obs["camera"]  # the dock may be loaded: no roll check
    assert obs["camera"]["ok"] is True  # zoom still checked



def test_face_at_labels_exchange_angles():
    from lightfall_endstation_7011.exchange.vision_service import face_at

    assert face_at(-268.485) == "A"
    assert face_at(90.0) == "A"
    assert face_at(-178.5) == "B"
    assert face_at(-90.0) is None
    assert face_at(None) is None


# --- zoom: dock angle and re-taught reference (2026-12-21) ----------------------------


def _pose_with_period(period_px):
    from dataclasses import replace as _replace

    from lightfall_endstation_7011.exchange.vision import llcam
    from .test_llcam import frame
    pose = llcam.camera_pose(frame("c_park"))
    g = llcam.GEOMETRY
    return _replace(pose, notch=llcam.NotchPeriod(period_px, 0.9),
                    zoom=period_px / g.notch_period_ref_px,
                    px_per_mm_dock=period_px / g.hole_pitch_mm)


def test_zoom_angle_factor_follows_the_dock_angle():
    from lightfall_endstation_7011.exchange.vision import llcam
    f, d, ex = llcam.zoom_angle_factor(-268.06)
    assert f == pytest.approx(1.0) and d == pytest.approx(0.0) and not ex
    f, d, ex = llcam.zoom_angle_factor(-272.7)
    assert d == pytest.approx(-4.64, abs=1e-6) and f < 1.0 and not ex
    assert 250.52 * f == pytest.approx(250.52 - 0.0999 * 4.64, abs=1e-3)
    assert llcam.zoom_angle_factor(-275.0)[2] is True          # extrapolated
    assert llcam.zoom_angle_factor(-178.06) == (1.0, None, False)  # face B: no notches
    assert llcam.zoom_angle_factor(None) == (1.0, None, False)


def test_overtravel_angle_alone_no_longer_reads_as_a_moved_camera():
    """2026-12-21: the sweep overtravel to -272.70 read zoom -0.42 % raw with the camera
    knocked -0.15 % earlier; the dock angle accounted for about -0.2 % of it."""
    # Unknocked camera at the overtravel angle: 250.06 px, -0.18 % raw.
    pose = _pose_with_period(250.06)
    old = camera_reading(pose)
    assert old["zoom_raw"] == pytest.approx(250.06 / 250.5, abs=1e-5)
    new = camera_reading(pose, ll_rot=-272.70)
    assert abs(new["zoom"] - 1.0) < 0.001 and new["ok"] is True
    assert new["zoom_angle_delta_deg"] == pytest.approx(-4.64, abs=1e-3)


def test_zoom_ref_replaces_the_calibration_for_the_moved_camera_check():
    # The knocked camera: -0.22 % vs calibration at the pass angle (249.95 px), and
    # 249.49 px at the overtravel angle (-0.42 % raw).
    ref = {"notch_period_px": 249.95}
    at_pass = camera_reading(_pose_with_period(249.95), ll_rot=-268.06, zoom_ref=ref)
    assert at_pass["zoom"] == pytest.approx(1.0) and at_pass["zoom_ref"] == "taught"
    assert at_pass["zoom_vs_calibration"] == pytest.approx(249.95 / 250.5, abs=1e-5)
    over = camera_reading(_pose_with_period(249.49), ll_rot=-272.70, zoom_ref=ref)
    assert over["ok"] is True and abs(over["zoom"] - 1.0) < 0.001
    # Knocked again by 0.5 %: trips against the taught reference.
    moved = camera_reading(_pose_with_period(249.95 * 1.005), ll_rot=-268.06, zoom_ref=ref)
    assert moved["ok"] is False and "taught zoom reference" in moved["problems"][0]
    # Within the taught reference but far from the calibration: the windows may not fit.
    far = camera_reading(_pose_with_period(250.5 * 0.985),
                         ll_rot=-268.06, zoom_ref={"notch_period_px": 250.5 * 0.986})
    assert far["ok"] is False and "vs calibration" in far["problems"][0]


def test_teach_zoom_ref_needs_a_parked_grabber_near_face_a_and_persists(tmp_path):
    from .test_llcam import _warp, frame
    good = frame("c_park")
    small = _warp(good, scale=0.998)
    svc = VisionService(ArrayCamera(small, small, small), tmp_path, preparer=lambda a: a)
    with pytest.raises(ValueError, match="parked"):
        svc.teach_zoom_ref(replace(_state("c_park"),
                                   positions={**_state("c_park").positions, "grabber_z": 10.0}))
    with pytest.raises(ValueError, match="pass angle"):
        svc.teach_zoom_ref(replace(_state("c_park"),
                                   positions={**_state("c_park").positions, "ll_rot": -178.06}))
    before = svc.observe(_state("c_park"))
    assert before["camera"]["zoom_ref"] == "calibration"
    taught = svc.teach_zoom_ref(_state("c_park"), note="camera knocked")
    assert taught["zoom_vs_calibration"] == pytest.approx(0.998, abs=0.001)
    after = svc.observe(_state("c_park"))
    assert after["camera"]["zoom_ref"] == "taught"
    assert after["camera"]["zoom"] == pytest.approx(1.0, abs=2e-4)
    reloaded = VisionService(ArrayCamera(), tmp_path, preparer=lambda a: a)
    assert reloaded.store.zoom_ref["notch_period_px"] == taught["notch_period_px"]
