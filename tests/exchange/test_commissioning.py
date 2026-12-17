import asyncio
from dataclasses import replace

import pytest

from lightfall_endstation_7011.exchange.commissioning import (
    MAX_SEQUENCE,
    CommissioningSession,
    SequenceItem,
)
from lightfall_endstation_7011.exchange.interlocks import AxisMove, CommandAction
from lightfall_endstation_7011.exchange.journal import Journal

from .fakes import FakeIO, ScriptedOperator


async def _direct(fn, *args):
    return fn(*args)


@pytest.fixture
def io():
    return FakeIO()


def run(coro):
    return asyncio.run(coro)


def _session(io, operator, tmp_path, preflight=True):
    s = CommissioningSession(io, operator, Journal(tmp_path / "j.jsonl"), run_blocking=_direct)
    if preflight:
        assert run(s.preflight())["passed"]
    return s


def test_proposals_refused_until_preflight_passes(io, tmp_path):
    op = ScriptedOperator()
    s = _session(io, op, tmp_path, preflight=False)
    out = run(s.propose("align_slot", AxisMove("ll_z", 144.4), "x"))
    assert out["decision"] == "refused" and "exchange_preflight" in out["violations"][0]

    io.preflight_report["catalog_connected"] = False
    assert not run(s.preflight())["passed"]
    out = run(s.propose("align_slot", AxisMove("ll_z", 144.4), "x"))
    assert "catalog is not connected" in out["violations"][0]
    assert op.asked == [] and io.moves == []
    assert [e["kind"] for e in s.journal.entries()] == ["preflight"]


def test_approved_move_runs_and_records_operator_verdict(io, tmp_path):
    op = ScriptedOperator([("approved", ""), ("ok", "dock moved smoothly")])
    s = _session(io, op, tmp_path)
    out = run(s.propose("align_slot", AxisMove("ll_z", 144.4), "centre slot 2"))
    assert io.moves == [("ll_z", 144.4)]
    assert out["decision"] == "approved" and out["outcome"] == "ok" and out["reached"]
    assert [r.kind for r in op.asked] == ["move", "outcome"]
    assert "144.600 → 144.400" in op.asked[0].lines[0]
    entry = s.journal.entries()[-1]
    assert entry["outcome_feedback"] == "dock moved smoothly"


def test_refused_move_never_reaches_operator(io, tmp_path):
    op = ScriptedOperator()
    s = _session(io, op, tmp_path)
    io.state = replace(io.state, positions={**io.state.positions, "grabber_z": 12.0})
    out = run(s.propose("align_slot", AxisMove("ll_z", 144.0), "x"))
    assert out["decision"] == "refused" and out["violations"]
    assert op.asked == [] and io.moves == []


def test_rejected_move_is_not_executed(io, tmp_path):
    op = ScriptedOperator([("rejected", "wrong slot, go to pos1")])
    s = _session(io, op, tmp_path)
    out = run(s.propose("align_slot", AxisMove("ll_z", 144.0), "x"))
    assert out["decision"] == "rejected" and out["feedback"] == "wrong slot, go to pos1"
    assert io.moves == []


def test_timeout_is_not_approval(io, tmp_path):
    op = ScriptedOperator([("timeout", "")])
    s = _session(io, op, tmp_path)
    run(s.propose("align_slot", AxisMove("ll_z", 144.0), "x"))
    assert io.moves == []


def test_state_change_during_approval_blocks_execution(io, tmp_path):
    def raise_grabber(fake):
        fake.state = replace(fake.state, positions={**fake.state.positions, "grabber_z": 10.0})

    io.on_snapshot = [lambda f: None, raise_grabber]  # before: fine; recheck: grabber up
    op = ScriptedOperator([("approved", "")])
    s = _session(io, op, tmp_path)
    out = run(s.propose("align_slot", AxisMove("ll_z", 144.0), "x"))
    assert "state changed" in out["error"] and io.moves == []


def test_hardware_failure_is_reported(io, tmp_path):
    io.fail_moves = True
    s = _session(io, ScriptedOperator([("approved", "")]), tmp_path)
    out = run(s.propose("align_slot", AxisMove("ll_z", 144.0), "x"))
    assert "following error" in out["error"]


class _ParkStopIO(FakeIO):
    """grabber_z ends on its lower stop at 4.02: the motor reports failure there."""

    stop_at: float = 4.02
    parks: bool = True

    def move(self, axis, target, timeout):
        if axis != "grabber_z":
            return super().move(axis, target, timeout)
        self.moves.append((axis, target))
        final = max(target, self.stop_at)
        self.state = replace(
            self.state,
            positions={**self.state.positions, "grabber_z": final},
            flags={**self.state.flags, "grabber_parked": self.parks and final <= self.stop_at},
        )
        raise RuntimeError("MoveStatus(done=False, success=False) has failed")


def _raised_io(parks=True):
    io = _ParkStopIO()
    io.parks = parks
    io.state = replace(io.state,
                       positions={**io.state.positions, "grabber_z": 9.15},
                       flags={**io.state.flags, "grabber_parked": False})
    return io


@pytest.mark.parametrize("target", [3.99, 0.0])
def test_move_ending_on_park_stop_counts_as_reached(tmp_path, target):
    io = _raised_io()
    op = ScriptedOperator([("approved", ""), ("ok", "")])
    s = _session(io, op, tmp_path)
    out = run(s.propose("extract", AxisMove("grabber_z", target), "park"))
    assert "error" not in out
    assert out["park_stop"] and out["reached"] and out["readback"] == 4.02
    assert "failed" in out["motor_status"]
    assert any("lower stop" in line for line in op.asked[1].lines)


def test_failure_short_of_park_stop_is_still_an_error(tmp_path):
    io = _raised_io(parks=False)  # stopped, but the parked switch is OFF
    s = _session(io, ScriptedOperator([("approved", "")]), tmp_path)
    out = run(s.propose("extract", AxisMove("grabber_z", 3.99), "park"))
    assert "failed" in out["error"] and not out.get("park_stop")


def test_missed_target_is_shown_to_operator(io, tmp_path):
    io.overshoot = 0.3
    op = ScriptedOperator([("approved", ""), ("not_ok", "stopped short")])
    s = _session(io, op, tmp_path)
    out = run(s.propose("align_slot", AxisMove("ll_z", 144.0), "x"))
    assert out["reached"] is False
    assert any("NOT land" in line for line in op.asked[1].lines)


def test_command_flow(io, tmp_path):
    io.state = replace(io.state, positions={**io.state.positions, "grabber_z": 27.9})
    op = ScriptedOperator([("approved", ""), ("ok", "collar visible")])
    s = _session(io, op, tmp_path)
    out = run(s.propose("grip", CommandAction("gripper_close"), "hold the peg"))
    assert io.commands == ["gripper_close"] and out["outcome"] == "ok"


def test_disabled_and_unknown_steps_refused(io, tmp_path):
    s = _session(io, ScriptedOperator(), tmp_path)
    assert run(s.propose("open_gate", CommandAction("gate_open"), "x"))["decision"] == "refused"
    assert run(s.propose("nope", AxisMove("ll_z", 144.0), "x"))["decision"] == "refused"


def test_teach_requires_approval(io, tmp_path):
    op = ScriptedOperator([("approved", ""), ("rejected", "not yet")])
    s = _session(io, op, tmp_path)
    run(s.teach("rotate_to_slot_view", "ll_rot.slot_view.face_a", 0.0))
    run(s.teach("clear_dock", "ll_z.clear", 120.0))
    assert s.journal.taught() == {"ll_rot.slot_view.face_a": 0.0}


def test_status_includes_taught_values(io, tmp_path):
    s = _session(io, ScriptedOperator([("approved", "")]), tmp_path)
    run(s.teach("rotate_to_slot_view", "ll_rot.slot_view.face_a", 0.0))
    status = run(s.status())
    assert status["taught"] == {"ll_rot.slot_view.face_a": 0.0}
    assert status["positions"]["grabber_z"] == 1.6


def test_status_carries_slot_hints(io, tmp_path):
    status = run(_session(io, ScriptedOperator(), tmp_path).status())
    assert status["slot_hints"][1]["ll_z"] == 132.0
    assert status["face_exchange_angles"]["A"] == -270.0


def _seq(*targets, step="align_slot", axis="ll_z"):
    return [SequenceItem(step, AxisMove(axis, t), f"to {t}") for t in targets]


def test_sequence_runs_every_action_with_its_own_dialogs(io, tmp_path):
    op = ScriptedOperator([("approved", ""), ("ok", "")] * 3)
    s = _session(io, op, tmp_path)
    out = run(s.propose_sequence(_seq(144.0, 143.0, 142.0)))
    assert io.moves == [("ll_z", 144.0), ("ll_z", 143.0), ("ll_z", 142.0)]
    assert out["completed"] == 3 and out["stop_reason"] is None and out["stopped_at"] is None
    assert [r.kind for r in op.asked] == ["move", "outcome"] * 3
    assert op.asked[0].title.startswith("[1/3] ") and op.asked[5].title.startswith("[3/3] ")
    assert s.journal.entries()[-1]["kind"] == "sequence"


@pytest.mark.parametrize("answers,reason", [
    ([("approved", ""), ("ok", ""), ("rejected", "no")], "operator decision: rejected"),
    ([("approved", ""), ("ok", ""), ("timeout", "")], "operator decision: timeout"),
    ([("approved", ""), ("ok", ""), ("approved", ""), ("not_ok", "dock lifted")],
     "operator outcome: not_ok"),
])
def test_sequence_stops_at_first_unclean_action(io, tmp_path, answers, reason):
    op = ScriptedOperator(list(answers))
    s = _session(io, op, tmp_path)
    out = run(s.propose_sequence(_seq(144.0, 143.0, 142.0)))
    assert out["stop_reason"] == reason and out["stopped_at"] == 2
    assert out["completed"] == 1 and len(out["results"]) == 2
    assert ("ll_z", 142.0) not in io.moves


def test_sequence_stops_on_interlock_refusal_without_asking(io, tmp_path):
    op = ScriptedOperator([("approved", ""), ("ok", "")])
    s = _session(io, op, tmp_path)
    out = run(s.propose_sequence(_seq(144.0, 100.0, 99.0)))  # 2nd step is 44 mm > 15
    assert out["stopped_at"] == 2 and out["stop_reason"].startswith("refused by the interlocks")
    assert len(op.asked) == 2 and io.moves == [("ll_z", 144.0)]


def test_sequence_stops_on_missed_target_and_on_hardware_error(io, tmp_path):
    io.overshoot = 0.3
    s = _session(io, ScriptedOperator([("approved", ""), ("ok", "")]), tmp_path)
    out = run(s.propose_sequence(_seq(144.0, 143.0)))
    assert out["stop_reason"] == "readback missed the target" and out["stopped_at"] == 1

    io.overshoot, io.fail_moves = 0.0, True
    s = _session(io, ScriptedOperator([("approved", "")]), tmp_path)
    out = run(s.propose_sequence(_seq(144.0, 143.0)))
    assert out["stop_reason"].startswith("hardware error")


def test_sequence_guard_can_stop_the_queue(io, tmp_path):
    op = ScriptedOperator([("approved", ""), ("ok", "")] * 3)
    s = _session(io, op, tmp_path)
    seen = []

    async def guard(record):
        seen.append(record["action"]["target"])
        return "dock deflection 0.4 mm" if len(seen) == 2 else None

    out = run(s.propose_sequence(_seq(144.0, 143.0, 142.0), guard=guard))
    assert out["stop_reason"] == "guard: dock deflection 0.4 mm" and out["stopped_at"] == 2
    assert seen == [144.0, 143.0] and len(io.moves) == 2


def test_sequence_size_limits(io, tmp_path):
    s = _session(io, ScriptedOperator(), tmp_path)
    with pytest.raises(ValueError):
        run(s.propose_sequence([]))
    with pytest.raises(ValueError):
        run(s.propose_sequence(_seq(*[144.0] * (MAX_SEQUENCE + 1))))
