"""Observation-based settling and the one-approval rotation sweep (2026-12-17)."""
import asyncio
from dataclasses import replace

import pytest

from lightfall_endstation_7011.exchange import vision_service as vs
from lightfall_endstation_7011.exchange.commissioning import CommissioningSession
from lightfall_endstation_7011.exchange.journal import Journal
from lightfall_endstation_7011.exchange.vision_service import SettleSpec, VisionService

from .fakes import FakeIO, ScriptedOperator, parked_state


# --- settling -------------------------------------------------------------------------


class _Frames:
    """Camera serving edge heights as bytes; the last one repeats."""

    def __init__(self, edges):
        self.edges = list(edges)
        self.grabs = 0

    def grab_jpeg(self):
        self.grabs += 1
        e = self.edges.pop(0) if len(self.edges) > 1 else self.edges[0]
        return str(e).encode()


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, dt):
        self.t += dt


@pytest.fixture
def fake_analyse(monkeypatch):
    monkeypatch.setattr(vs, "analyse",
                        lambda img, *a, **k: {"dock": {"edge_y": img, "over_axis": True}})


def _svc(tmp_path, edges):
    return VisionService(_Frames(edges), tmp_path, preparer=lambda b: float(b.decode()))


def _settle(svc, before, spec=None):
    clock = _Clock()
    return svc.observe_settled(parked_state(), "x", True, before, spec or SettleSpec(),
                               clock=clock, sleep=clock.sleep)


def test_settle_waits_through_stale_frames_until_the_reading_moves(tmp_path, fake_analyse):
    # pre-move frame 843.2, served twice more (stale), then the dock moves to 845.0
    edges = [843.2, 843.2, 843.2, 844.3, 845.0, 845.0, 845.05, 844.98]
    obs = _settle(_svc(tmp_path, edges), {"edge_y": 843.2})
    st = obs["settle"]
    assert st["settled"] and st["reason"].startswith("changed")
    assert obs["dock"]["edge_y"] == pytest.approx(844.98)
    assert st["edge_mean"] == pytest.approx((845.0 + 845.05 + 844.98) / 3, abs=1e-3)
    assert st["new_frames"] < st["grabs"]  # the repeated frame was skipped


def test_unchanged_reading_is_accepted_only_after_the_quiet_time(tmp_path, fake_analyse):
    svc = _svc(tmp_path, [843.2, 843.25, 843.2, 843.22])
    obs = _settle(svc, {"edge_y": 843.2}, SettleSpec(quiet_s=3.0))
    assert obs["settle"]["settled"] and "no change" in obs["settle"]["reason"]
    assert obs["settle"]["seconds"] >= 3.0


def test_drifting_image_times_out_with_a_warning(tmp_path, fake_analyse):
    svc = _svc(tmp_path, [843.0 + 0.5 * i for i in range(200)])
    obs = _settle(svc, {"edge_y": 842.0}, SettleSpec(timeout_s=4.0))
    assert not obs["settle"]["settled"] and obs["settle"]["reason"] == "timeout"
    assert any("did not settle" in w for w in obs["warnings"])


def test_without_a_before_reading_three_agreeing_frames_suffice(tmp_path, fake_analyse):
    obs = _settle(_svc(tmp_path, [843.0, 843.1, 843.05, 843.0]), None)
    assert obs["settle"]["settled"] and obs["settle"]["new_frames"] == 3


# --- rotation sweep -------------------------------------------------------------------


REF_Y = 842.79


class _SweepVision:
    """Edge height from the dock angle: dy = 2 px per degree below -268.2."""

    def __init__(self, io, over_axis=True):
        self.io = io
        self.over_axis = over_axis
        self.labels = []

    def metrics_now(self, state):
        return {"edge_y": 0.0}

    def observe_settled(self, state, label, gripper_cmd_open=None, before=None):
        self.labels.append(label)
        rot = self.io.state.positions["ll_rot"]
        edge = REF_Y + 2.0 * (-268.2 - rot)
        return {"dock": {"edge_y": edge, "over_axis": self.over_axis},
                "rotation": {"face": "face_a", "ref_dock_y": REF_Y,
                             "dy_px": round(edge - REF_Y, 2)},
                "settle": {"settled": True, "seconds": 1.0, "edge_mean": edge}}

    def observe(self, state, label="observe", gripper_cmd_open=None):
        return self.observe_settled(state, label)


async def _direct(fn, *args):
    return fn(*args)


def _session(tmp_path, answers, io=None, over_axis=True):
    io = io or FakeIO(state=parked_state(ll_rot=-269.2, grabber_z=4.02))
    s = CommissioningSession(io, ScriptedOperator(answers), Journal(tmp_path / "j.jsonl"),
                             run_blocking=_direct, vision=_SweepVision(io, over_axis))
    assert asyncio.run(s.preflight())["passed"]
    return s


def test_sweep_asks_once_approaches_from_one_side_and_finds_the_crossing(tmp_path):
    s = _session(tmp_path, [("approved", ""), ("ok", "")])
    out = asyncio.run(s.rotation_sweep("check_rotation", -270.2, -267.7))
    # default overtravel 1.5 deg: more than the ~1.2 deg ll_rot backlash
    assert [m for m in s.io.moves] == [("ll_rot", t) for t in
                                      (-271.7, -270.2, -269.7, -269.2, -268.7, -268.2, -267.7)]
    assert len(s.approver.asked) == 2  # one approval, one verdict
    assert s.approver.asked[0].title.startswith("Rotation sweep: 7 moves")
    assert out["approach_from"] == "negative" and out["stop_reason"] is None
    points = [r for r in out["table"] if r["kind"] == "point"]
    assert [r["dy_px"] for r in points] == [4.0, 3.0, 2.0, 1.0, 0.0, -1.0]
    assert out["crossings"] == [pytest.approx(-268.2)]
    assert out["closest"]["readback"] == pytest.approx(-268.2)
    assert all(r["outcome"] == "ok" for r in out["results"])
    kinds = [e["kind"] for e in s.journal.entries()]
    assert kinds.count("move") == 7 and "rotation_sweep" in kinds


def test_sweep_finishes_at_the_crossing_approached_from_the_sweep_side(tmp_path):
    s = _session(tmp_path, [("approved", ""), ("ok", "")])
    out = asyncio.run(s.rotation_sweep("check_rotation", -270.2, -267.7, target_dy_px=0.5,
                                       finish_at="crossing"))
    # crossing at -268.45 lies behind the last point (-267.7): overtravel 1.5 deg past it
    # on the negative side, then onto it from the negative side
    assert s.io.moves[-2:] == [("ll_rot", pytest.approx(-269.95)),
                               ("ll_rot", pytest.approx(-268.45))]
    assert len(s.approver.asked) == 2  # still one approval, one verdict
    assert "crossing" in " ".join(s.approver.asked[0].lines)
    f = out["finish"]
    assert f["target"] == pytest.approx(-268.45) and f["dy_px"] == pytest.approx(0.5)
    assert [r["kind"] for r in out["table"]][-2:] == ["finish_overtravel", "finish"]
    assert out["crossings"] == [pytest.approx(-268.45)]  # the finish rows are not points
    assert any("Finished at ll_rot" in line for line in s.approver.asked[1].lines)


def test_sweep_finish_ahead_needs_no_overtravel_and_no_crossing_skips(tmp_path):
    s = _session(tmp_path, [("approved", ""), ("ok", "")])
    out = asyncio.run(s.rotation_sweep("check_rotation", -270.2, -268.7, finish_at=-268.2))
    assert s.io.moves[-1] == ("ll_rot", -268.2) and out["finish"]["overtravel"] is None
    s2 = _session(tmp_path, [("approved", ""), ("ok", "")])
    out2 = asyncio.run(s2.rotation_sweep("check_rotation", -270.2, -268.7,
                                         target_dy_px=-5.0, finish_at="crossing"))
    assert "skipped" in out2["finish"] and s2.io.moves[-1] == ("ll_rot", -268.7)
    with pytest.raises(ValueError, match="finish_at"):
        asyncio.run(s2.rotation_sweep("check_rotation", -270.2, -268.7, finish_at="middle"))


def test_small_overtravel_is_flagged_in_the_approval(tmp_path):
    s = _session(tmp_path, [("approved", ""), ("ok", "")])
    asyncio.run(s.rotation_sweep("check_rotation", -270.2, -267.7, overtravel_deg=0.5))
    assert any("backlash" in w for w in s.approver.asked[0].warnings)


def test_sweep_target_dy_and_negative_direction(tmp_path):
    s = _session(tmp_path, [("approved", ""), ("ok", "")])
    out = asyncio.run(s.rotation_sweep("ret_check_rotation", -268.2, -269.2, step_deg=0.5,
                                       overtravel_deg=0.3, target_dy_px=1.0))
    assert s.io.moves[0] == ("ll_rot", -267.9)
    assert out["approach_from"] == "positive"
    assert out["crossings"] == [pytest.approx(-268.7)]


def test_sweep_refused_unless_parked_or_for_other_steps(tmp_path):
    io = FakeIO(state=parked_state(ll_rot=-269.2, grabber_z=20.0))
    s = _session(tmp_path, [], io=io)
    out = asyncio.run(s.rotation_sweep("check_rotation", -270.2, -267.7))
    assert out["decision"] == "refused" and "parked" in out["violations"][0]
    assert s.approver.asked == [] and io.moves == []
    with pytest.raises(ValueError, match="rotation sweeps are for"):
        asyncio.run(_session(tmp_path, []).rotation_sweep("approach", -270.2, -267.7))
    with pytest.raises(ValueError, match="at most"):
        asyncio.run(_session(tmp_path, []).rotation_sweep("check_rotation", -275, -265, 0.5))


def test_sweep_rejection_moves_nothing(tmp_path):
    s = _session(tmp_path, [("rejected", "not now")])
    out = asyncio.run(s.rotation_sweep("check_rotation", -270.2, -267.7))
    assert out["decision"] == "rejected" and s.io.moves == []


def test_sweep_stops_when_the_dock_is_not_over_the_axis(tmp_path):
    s = _session(tmp_path, [("approved", ""), ("ok", "")], over_axis=False)
    out = asyncio.run(s.rotation_sweep("check_rotation", -270.2, -267.7))
    assert len(s.io.moves) == 1 and "not over the grabber axis" in out["stop_reason"]
    assert len(s.approver.asked) == 2  # still asks for the verdict on what ran


def test_sweep_stops_if_the_grabber_leaves_park(tmp_path):
    io = FakeIO(state=parked_state(ll_rot=-269.2, grabber_z=4.02))

    def unpark(fio):
        fio.state = replace(fio.state, flags={**fio.state.flags, "grabber_parked": False})

    s = _session(tmp_path, [("approved", ""), ("ok", "")], io=io)
    # snapshots: gate, then per move: pre-check, metrics-before, after. Unpark before move 2.
    io.on_snapshot = [lambda f: None] * 4 + [unpark]
    out = asyncio.run(s.rotation_sweep("check_rotation", -270.2, -267.7))
    assert len(io.moves) == 1 and "parked" in out["stop_reason"]


def test_moves_observe_the_settled_image_against_the_pre_move_frame(tmp_path):
    seen = {}

    class V(_SweepVision):
        def metrics_now(self, state):
            return {"edge_y": 843.2}

        def observe_settled(self, state, label, gripper_cmd_open=None, before=None):
            seen["before"] = before
            return super().observe_settled(state, label, gripper_cmd_open, before)

    io = FakeIO(state=parked_state(ll_rot=-269.2, grabber_z=4.02))
    s = CommissioningSession(io, ScriptedOperator([("approved", ""), ("ok", "")]),
                             Journal(tmp_path / "j.jsonl"), run_blocking=_direct,
                             vision=V(io))
    asyncio.run(s.preflight())
    from lightfall_endstation_7011.exchange.interlocks import AxisMove
    out = asyncio.run(s.propose("check_rotation", AxisMove("ll_rot", -269.0), "x"))
    assert seen["before"] == {"edge_y": 843.2} and out["vision"]["settle"]["settled"]
