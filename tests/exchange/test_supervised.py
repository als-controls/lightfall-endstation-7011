"""Supervised runs: one approval per task; emergency stop or pause decided in code."""
import asyncio
import copy

import pytest

from lightfall_endstation_7011.exchange import supervised as sup
from lightfall_endstation_7011.exchange.commissioning import CommissioningSession, SequenceItem
from lightfall_endstation_7011.exchange.estop import EmergencyStop
from lightfall_endstation_7011.exchange.interlocks import AxisMove, CommandAction
from lightfall_endstation_7011.exchange.journal import Journal, trust_report
from lightfall_endstation_7011.exchange.vision_service import GuardSpec, QueueGuard

from .fakes import FakeIO, ScriptedOperator, parked_state


def run(coro):
    return asyncio.run(coro)


async def _direct(fn, *args):
    return fn(*args)


def _obs(deflection=0.0, camera=None, gripper=None, seated=False, over_axis=True,
         camera_ok=True):
    o = {"dock": {"deflection_mm": deflection, "camera_ok": camera_ok, "over_axis": over_axis},
         "camera": camera or {"ok": True}, "peg": {"seated": seated}}
    if gripper:
        o["gripper"] = {"state": gripper}
    return o


class _Vision:
    """Returns scripted observations (the last one repeats)."""

    def __init__(self, script=None):
        self.script = list(script or [_obs()])
        self.labels = []

    def _next(self):
        o = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        return copy.deepcopy(o)

    def metrics_now(self, state):
        return {"edge_y": 0.0}

    def observe_settled(self, state, label, gripper_cmd_open=None, before=None):
        self.labels.append(label)
        return self._next()

    def observe(self, state, label="observe", gripper_cmd_open=None):
        self.labels.append(label)
        return self._next()


def _session(tmp_path, answers=(), vision=None, io=None, start=True):
    e = EmergencyStop()
    op = ScriptedOperator(list(answers))
    s = CommissioningSession(io or FakeIO(), op, Journal(tmp_path / "j.jsonl"),
                             run_blocking=_direct, vision=vision or _Vision(), estop=e)
    assert run(s.preflight())["passed"]
    if start:
        op.answers.insert(0, ("approved", ""))
        assert run(s.start_supervised("hole 1 -> hole 2"))["decision"] == "approved"
    return s, op, e


def _moves(*targets, step="align_slot", axis="ll_z"):
    return [SequenceItem(step, AxisMove(axis, t), "test") for t in targets]


# --- starting, resuming, ending ---------------------------------------------------------


def test_start_asks_once_and_queue_then_runs_without_dialogs(tmp_path):
    s, op, e = _session(tmp_path)
    out = run(s.propose_sequence(_moves(144.4, 144.2), supervised=True))
    assert out["approval"] == "supervised" and out["completed"] == 2 and not out["stop_reason"]
    assert [r.kind for r in op.asked] == ["move"]  # only the start
    assert s.io.moves == [("ll_z", 144.4), ("ll_z", 144.2)]
    moves = [x for x in s.journal.entries() if x["kind"] == "move"]
    assert all(m["approval"] == "supervised" and m["run_id"] == s.supervised.id for m in moves)
    assert s.supervised.moves == 2 and s.supervised.state == sup.ACTIVE


def test_start_refused_while_estop_latched_or_without_camera(tmp_path):
    s, op, e = _session(tmp_path, start=False)
    e.trip("x", source="panel")
    assert run(s.start_supervised("t"))["decision"] == "refused"
    s2 = CommissioningSession(FakeIO(), ScriptedOperator(), Journal(tmp_path / "k.jsonl"),
                              run_blocking=_direct, estop=EmergencyStop())
    run(s2.preflight())
    assert "Load Lock Cam" in run(s2.start_supervised("t"))["violations"][0]
    assert op.asked == []


def test_rejected_start_leaves_no_run(tmp_path):
    s, op, e = _session(tmp_path, answers=[("rejected", "not today")], start=False)
    assert run(s.start_supervised("t"))["decision"] == "rejected"
    assert s.supervised is None
    with pytest.raises(ValueError, match="no supervised run"):
        run(s.propose_sequence(_moves(144.4), supervised=True))


def test_supervised_queue_needs_motor_moves_in_promoted_steps(tmp_path):
    s, op, e = _session(tmp_path)
    with pytest.raises(ValueError, match="motor moves only"):
        run(s.propose_sequence([SequenceItem("align_slot", CommandAction("gripper_close"), "")],
                               supervised=True))
    with pytest.raises(ValueError, match="not for"):
        run(s.propose_sequence(_moves(144.4, step="grip"), supervised=True))
    assert s.io.moves == []


def test_end_asks_one_verdict_applied_to_every_move(tmp_path):
    s, op, e = _session(tmp_path, answers=[("ok", "smooth")])
    run(s.propose_sequence(_moves(144.4, 144.2), supervised=True))
    out = run(s.end_supervised("two moves"))
    assert out["decision"] == "ok" and s.supervised.state == sup.ENDED
    assert [r.kind for r in op.asked] == ["move", "outcome"]
    report = trust_report(s.journal.entries())
    assert report["steps"]["align_slot"]["outcome_ok"] == 2
    assert report["supervised_runs"][0]["decision"] == "ok"
    with pytest.raises(ValueError, match="no supervised run"):
        run(s.propose_sequence(_moves(144.0), supervised=True))


def test_time_limit_pauses_the_run(tmp_path):
    s, op, e = _session(tmp_path)
    s.supervised.started -= 3 * 3600
    with pytest.raises(ValueError, match="time is up"):
        run(s.propose_sequence(_moves(144.4), supervised=True))
    assert s.supervised.state == sup.PAUSED and s.io.moves == []


# --- emergency stop triggers ------------------------------------------------------------


def test_missed_readback_trips_the_emergency_stop(tmp_path):
    io = FakeIO(overshoot=1.0)
    s, op, e = _session(tmp_path, io=io)
    out = run(s.propose_sequence(_moves(144.4, 144.2), supervised=True))
    assert "EMERGENCY STOP" in out["stop_reason"] and "missed" in out["stop_reason"]
    assert e.tripped and e.state().source == "supervised"
    assert io.moves == [("ll_z", 144.4)]
    assert s.supervised.state == sup.PAUSED and len(s.supervised.estops) == 1


def test_deflection_step_trips_the_emergency_stop(tmp_path):
    v = _Vision([_obs(0.0), _obs(0.02), _obs(0.15)])  # prime, move 1, move 2: +0.13 step
    s, op, e = _session(tmp_path, vision=v)
    out = run(s.propose_sequence(_moves(144.4, 144.2, 144.0), supervised=True))
    assert e.tripped and "one step" in out["stop_reason"]
    assert s.io.moves == [("ll_z", 144.4), ("ll_z", 144.2)]


def test_moved_camera_trips_the_emergency_stop(tmp_path):
    zoom = {"ok": False, "problems": ["zoom +0.50 % vs calibration (limit ±0.3 %)"]}
    v = _Vision([_obs(), _obs(camera=zoom)])
    s, op, e = _session(tmp_path, vision=v)
    run(s.propose_sequence(_moves(144.4, 144.2), supervised=True))
    assert e.tripped

    v2 = _Vision([_obs(), _obs(camera_ok=False)])  # fixed chamber region shifted
    s2, _, e2 = _session(tmp_path / "b", vision=v2)
    run(s2.propose_sequence(_moves(144.4), supervised=True))
    assert e2.tripped


# --- pauses -----------------------------------------------------------------------------


def test_roll_alone_only_pauses(tmp_path):
    roll = {"ok": False, "problems": ["roll +0.077° vs the baseline of this pose (limit ±0.05°)"]}
    v = _Vision([_obs(), _obs(camera=roll)])
    s, op, e = _session(tmp_path, vision=v)
    out = run(s.propose_sequence(_moves(144.4, 144.2), supervised=True))
    assert not e.tripped and "paused" in out["stop_reason"]
    assert s.supervised.state == sup.PAUSED and "roll" in s.supervised.pause_reason


def test_total_deflection_and_refusal_pause_without_estop(tmp_path):
    v = _Vision([_obs(0.30), _obs(0.37)])
    s, op, e = _session(tmp_path, vision=v)
    run(s.propose_sequence(_moves(144.4), guard=QueueGuard(GuardSpec(max_deflection_step_mm=None)),
                           supervised=True))
    assert not e.tripped and "beyond" in s.supervised.pause_reason

    io = FakeIO(state=parked_state(grabber_z=12.0))  # grabber up: ll_z refused
    s2, _, e2 = _session(tmp_path / "b", io=io)
    out = run(s2.propose_sequence(_moves(144.0), supervised=True))
    assert not e2.tripped and "refused by the interlocks" in out["stop_reason"]
    assert io.moves == [] and s2.supervised.state == sup.PAUSED


def test_paused_run_refuses_queues_until_the_operator_resumes(tmp_path):
    roll = {"ok": False, "problems": ["roll +0.06°"]}
    v = _Vision([_obs(), _obs(camera=roll), _obs()])
    s, op, e = _session(tmp_path, answers=[("approved", "checked, backlash")], vision=v)
    run(s.propose_sequence(_moves(144.4), supervised=True))
    with pytest.raises(ValueError, match="paused"):
        run(s.propose_sequence(_moves(144.2), supervised=True))
    out = run(s.resume_supervised("re-approached ll_rot"))
    assert out["decision"] == "approved" and s.supervised.state == sup.ACTIVE
    assert run(s.propose_sequence(_moves(144.2), supervised=True))["completed"] == 1


def test_resume_refused_while_the_estop_is_latched(tmp_path):
    s, op, e = _session(tmp_path)
    e.trip("operator pressed STOP", source="panel")
    assert s.supervised.state == sup.PAUSED and len(s.supervised.pauses) == 1
    assert run(s.resume_supervised())["decision"] == "refused"
    e.reset()
    op.answers.append(("approved", ""))
    assert run(s.resume_supervised())["decision"] == "approved"


def test_seating_pauses_for_the_grip_and_extract_needs_a_closed_gripper(tmp_path):
    io = FakeIO(state=parked_state(ll_rot=-268.06, grabber_z=20.0))
    v = _Vision([_obs(), _obs(), _obs(seated=True), _obs(gripper="open")])
    s, op, e = _session(tmp_path, answers=[("approved", "")], vision=v, io=io)
    guard = QueueGuard(GuardSpec(stop_when=("seated",), max_grabber_error_mm=None))
    out = run(s.propose_sequence(_moves(21.0, 22.0, 22.5, step="approach", axis="grabber_z"),
                                 guard=guard, supervised=True))
    assert "paused for the grip" in out["stop_reason"]
    assert s.supervised.awaiting_grip and s.supervised.state == sup.PAUSED
    with pytest.raises(ValueError, match="paused"):
        run(s.propose_sequence(_moves(20.0, step="extract", axis="grabber_z"), supervised=True))
    run(s.resume_supervised("operator closed the gripper"))
    assert not s.supervised.awaiting_grip
    # the camera still sees the gripper open: extract pauses before anything moves
    n = len(io.moves)
    out = run(s.propose_sequence(_moves(20.0, step="extract", axis="grabber_z"), supervised=True))
    assert "needs the gripper closed" in out["stop_reason"] and len(io.moves) == n
    assert not e.tripped


def test_retract_needs_the_camera_to_see_the_gripper_open(tmp_path):
    io = FakeIO(state=parked_state(ll_rot=-268.06, grabber_z=30.0))
    v = _Vision([_obs(gripper="closed")])
    s, op, e = _session(tmp_path, vision=v, io=io)
    out = run(s.propose_sequence(_moves(28.0, step="ret_retract", axis="grabber_z"),
                                 supervised=True))
    assert "needs the gripper open" in out["stop_reason"] and io.moves == []


def test_panel_estop_mid_queue_pauses_the_run(tmp_path):
    io = FakeIO()
    s, op, e = _session(tmp_path, io=io)
    io.on_snapshot = [lambda _io: None, lambda _io: None, lambda _io: None,
                      lambda _io: e.trip("STOP pressed", source="panel")]
    out = run(s.propose_sequence(_moves(144.4, 144.2, 144.0), supervised=True))
    assert "paused" in out["stop_reason"] or "EMERGENCY" in out["stop_reason"]
    assert s.supervised.state == sup.PAUSED and len(io.moves) < 3


# --- supervised sweeps --------------------------------------------------------------------


REF_Y = 842.79


class _SweepVision(_Vision):
    """Edge height from the dock angle: dy = 2 px per degree, 0 at -268.2."""

    def __init__(self, io, camera=None):
        super().__init__()
        self.io = io
        self.camera = camera

    def observe_settled(self, state, label, gripper_cmd_open=None, before=None):
        rot = self.io.state.positions["ll_rot"]
        edge = REF_Y + 2.0 * (-268.2 - rot)
        o = {"dock": {"edge_y": edge, "over_axis": True},
             "rotation": {"face": "face_a", "ref_dock_y": REF_Y, "dy_px": round(edge - REF_Y, 2)},
             "settle": {"settled": True, "seconds": 1.0, "edge_mean": edge}}
        if self.camera:
            o["camera"] = self.camera
        return o


def _sweep_session(tmp_path, camera=None):
    io = FakeIO(state=parked_state(ll_rot=-269.2, grabber_z=4.02))
    return _session(tmp_path, vision=_SweepVision(io, camera), io=io)


def test_supervised_sweep_runs_without_dialogs_and_confirms_the_angle(tmp_path):
    s, op, e = _sweep_session(tmp_path)
    out = run(s.rotation_sweep("check_rotation", -270.0, -267.5, 0.5, 2.5, 0.0, "",
                               -268.2, supervised=True))
    assert [r.kind for r in op.asked] == ["move"]  # only the run start
    assert out["approval"] == "supervised" and out["stop_reason"] is None
    assert s.io.state.positions["ll_rot"] == -268.2 and s.supervised.state == sup.ACTIVE


def test_supervised_sweep_pauses_when_the_crossing_is_far_from_the_finish(tmp_path):
    s, op, e = _sweep_session(tmp_path)
    out = run(s.rotation_sweep("check_rotation", -270.0, -267.5, 0.5, 2.5, 0.0, "",
                               -269.5, supervised=True))  # crossing at -268.2: 1.3 deg away
    assert "1.30 deg" in out["stop_reason"] and s.supervised.state == sup.PAUSED
    assert not e.tripped


def test_supervised_sweep_trips_on_a_moved_camera(tmp_path):
    zoom = {"ok": False, "problems": ["zoom +0.5 %"]}
    s, op, e = _sweep_session(tmp_path, camera=zoom)
    out = run(s.rotation_sweep("check_rotation", -270.0, -267.5, 0.5, 2.5, 0.0, "",
                               -268.2, supervised=True))
    assert e.tripped and "EMERGENCY STOP" in out["stop_reason"] and len(s.io.moves) == 1


def test_supervised_sweep_needs_an_active_run(tmp_path):
    io = FakeIO(state=parked_state(ll_rot=-269.2, grabber_z=4.02))
    s, op, e = _session(tmp_path, vision=_SweepVision(io), io=io, start=False)
    with pytest.raises(ValueError, match="no active supervised run"):
        run(s.rotation_sweep("check_rotation", -270.0, -267.5, supervised=True))
