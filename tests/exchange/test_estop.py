"""Emergency stop: the latch, the hardware layer and the commissioning session."""
import asyncio

import pytest

from lightfall_endstation_7011.exchange.commissioning import CommissioningSession, SequenceItem
from lightfall_endstation_7011.exchange.config import ExchangeConfig
from lightfall_endstation_7011.exchange.estop import EmergencyStop, EmergencyStopLatched
from lightfall_endstation_7011.exchange.hardware import CatalogIO, HardwareError
from lightfall_endstation_7011.exchange.interlocks import AxisMove
from lightfall_endstation_7011.exchange.journal import Journal

from .fakes import FakeIO, ScriptedOperator
from .test_hardware import _Catalog, _Info, _Motor, _Sig, _Status


def run(coro):
    return asyncio.run(coro)


async def _direct(fn, *args):
    return fn(*args)


# --- the latch ----------------------------------------------------------------------


def test_trip_calls_every_stopper_even_after_a_failure_and_latches():
    e = EmergencyStop()
    calls = []

    def broken():
        calls.append("broken")
        raise RuntimeError("CA timeout")

    e.register_stopper("a", broken)
    e.register_stopper("b", lambda: calls.append("b"))
    events = []
    e.add_listener(lambda state, event: events.append((event, state.tripped)))
    out = e.trip("dock lifted", source="panel")
    assert calls == ["broken", "b"] and e.tripped
    assert out["stoppers"]["a"].startswith("FAILED") and out["stoppers"]["b"] == "stop sent"
    assert events == [("trip", True)]
    with pytest.raises(EmergencyStopLatched, match="Sample Transfer panel"):
        e.check()


def test_second_trip_sends_stops_again_but_keeps_the_first_reason():
    e = EmergencyStop()
    n = []
    e.register_stopper("a", lambda: n.append(1))
    e.trip("first", source="panel")
    e.trip("second", source="agent")
    assert len(n) == 2 and e.state().reason == "first" and e.state().source == "panel"


def test_reset_clears_and_notifies():
    e = EmergencyStop()
    events = []
    e.add_listener(lambda state, event: events.append(event))
    e.reset("operator")  # not tripped: no event
    e.trip("x")
    out = e.reset("panel: operator")
    assert not e.tripped and out["was"]["reason"] == "x" and events == ["trip", "reset"]
    e.check()


# --- hardware -----------------------------------------------------------------------


def _catalog_io(estop, **motors):
    records = {"ll_z": "BL701:acr01:m3", "grabber_z": "BL701:acr01:m6"}
    cat = _Catalog(by_prefix={records[k]: _Info(m) for k, m in motors.items()})
    return CatalogIO(ExchangeConfig(), lambda: cat, signal_factory=lambda pv: _Sig(1),
                     estop=estop)


def test_latched_stop_refuses_moves_and_trip_stops_resolved_axes():
    e = EmergencyStop()
    m3, m6 = _Motor(144.6), _Motor(1.6)
    io = _catalog_io(e, ll_z=m3, grabber_z=m6)
    io.snapshot()  # resolves every axis it can
    e.trip("test")
    assert m3.stopped and m6.stopped
    with pytest.raises(HardwareError, match="not moved"):
        io.move("ll_z", 140.0, 5)
    assert m3.position == 144.6
    e.reset()
    assert io.move("ll_z", 140.0, 5) == 140.0


def test_move_interrupted_by_the_stop_is_reported_as_such():
    e = EmergencyStop()

    class _Tripping(_Motor):
        def set(self, target):
            e.trip("mid-move")
            return _Status(fail=True)

    io = _catalog_io(e, grabber_z=_Tripping(10.0))
    with pytest.raises(HardwareError, match="stopped by the emergency stop"):
        io.move("grabber_z", 12.0, 5)

    class _Completes(_Motor):  # a stop that completes the status without an error
        def set(self, target):
            self.position = target - 1.0
            e.trip("mid-move")
            return _Status(fail=False)

    e.reset()
    io = _catalog_io(e, grabber_z=_Completes(10.0))
    with pytest.raises(HardwareError, match="stopped by the emergency stop at 11.0"):
        io.move("grabber_z", 12.0, 5)


# --- commissioning session ------------------------------------------------------------


def _session(io, operator, tmp_path, estop):
    s = CommissioningSession(io, operator, Journal(tmp_path / "j.jsonl"), run_blocking=_direct,
                             estop=estop)
    assert run(s.preflight())["passed"]
    return s


def test_latched_stop_refuses_proposals_without_asking(tmp_path):
    e, io, op = EmergencyStop(), FakeIO(), ScriptedOperator()
    s = _session(io, op, tmp_path, e)
    e.trip("operator pressed STOP", source="panel")
    out = run(s.propose("align_slot", AxisMove("ll_z", 144.4), "x"))
    assert out["decision"] == "refused" and "EMERGENCY STOP" in out["violations"][0]
    assert op.asked == [] and io.moves == []
    assert run(s.status())["emergency_stop"]["tripped"] is True
    kinds = [x["kind"] for x in s.journal.entries()]
    assert "estop" in kinds and kinds[-1] == "move"


def test_trip_during_batch_queue_stops_at_the_next_move(tmp_path):
    e, op = EmergencyStop(), ScriptedOperator([("approved", ""), ("ok", "")])

    class _IO(FakeIO):
        def move(self, axis, target, timeout):
            final = super().move(axis, target, timeout)
            if len(self.moves) == 1:
                e.trip("dock snagged", source="panel")
            return final

    io = _IO()
    s = _session(io, op, tmp_path, e)
    items = [SequenceItem("clear_dock", AxisMove("ll_z", t), "out") for t in (130.0, 115.0)]
    out = run(s.propose_sequence(items, batch=True))
    assert io.moves == [("ll_z", 130.0)]
    assert out["stop_reason"].startswith("emergency stop")
    assert out["results"][1]["estop"] is True
    e.reset("panel")
    op.answers += [("approved", ""), ("ok", "")]
    out = run(s.propose("clear_dock", AxisMove("ll_z", 115.0), "again"))
    assert out["outcome"] == "ok" and io.moves[-1] == ("ll_z", 115.0)


def test_trip_during_per_action_queue_refuses_the_rest(tmp_path):
    e = EmergencyStop()
    op = ScriptedOperator([("approved", ""), ("ok", "")])

    class _IO(FakeIO):
        def move(self, axis, target, timeout):
            e.trip("stop", source="agent")
            return super().move(axis, target, timeout)

    io = _IO()
    s = _session(io, op, tmp_path, e)
    items = [SequenceItem("align_slot", AxisMove("ll_z", t), "x") for t in (144.4, 144.2)]
    out = run(s.propose_sequence(items))
    assert io.moves == [("ll_z", 144.4)] and out["stopped_at"] == 2
    assert "emergency stop" in out["stop_reason"] and len(op.asked) == 2
