from dataclasses import replace

import pytest

from lightfall_endstation_7011.exchange.config import ExchangeConfig, Limits
from lightfall_endstation_7011.exchange.interlocks import AxisMove, CommandAction, check

from .fakes import parked_state

CFG = ExchangeConfig()


def _state(**pos):
    return parked_state(**pos)


def _flags(state, **flags):
    return replace(state, flags={**state.flags, **flags})


def test_parked_dock_move_allowed():
    assert check(AxisMove("ll_z", 140.0), _state(), CFG).allowed


@pytest.mark.parametrize("axis,target", [("ll_z", 140.0), ("ll_rot", -180.0), ("theta", 180.0)])
def test_dock_and_theta_refused_with_grabber_raised(axis, target):
    verdict = check(AxisMove(axis, target), _state(grabber_z=10.0), CFG)
    assert not verdict.allowed
    assert "grabber" in verdict.violations[0]


def test_step_size_limit():
    verdict = check(AxisMove("ll_z", 144.6 + 20), _state(), CFG)
    assert not verdict.allowed
    assert "commissioning limit" in verdict.violations[0]


def test_fast_move_up_to_approach_height_allowed():
    assert check(AxisMove("grabber_z", 23.0), _state(), CFG).allowed


@pytest.mark.parametrize("current,target,ok", [
    (24.0, 25.0, True), (24.0, 26.5, False), (27.0, 28.0, True), (28.0, 23.0, False),
    (1.6, 25.0, False),
    # 2 mm near the dock since 2026-12-17 (Ron), with 0.005 mm slack for readback noise
    (26.0, 28.0, True), (28.0, 26.0, True), (24.0, 26.004, True), (24.0, 26.01, False),
    (24.35005, 22.35, True), (30.35, 28.34, False),
])
def test_fine_steps_near_the_peg(current, target, ok):
    assert check(AxisMove("grabber_z", target), _state(grabber_z=current), CFG).allowed is ok


def test_chamber_entry_refused_until_enabled():
    top = CFG.limits.grabber_ll_max_mm
    verdict = check(AxisMove("grabber_z", top + 0.5), _state(grabber_z=top), CFG)
    assert not verdict.allowed
    assert any("chamber" in v for v in verdict.violations)


def test_chamber_entry_needs_gate_open_when_enabled():
    cfg = ExchangeConfig(limits=Limits(chamber_enabled=True))
    top = cfg.limits.grabber_ll_max_mm
    closed = _state(grabber_z=top)
    assert not check(AxisMove("grabber_z", top + 0.5), closed, cfg).allowed
    opened = _flags(closed, gate_open=True)
    assert check(AxisMove("grabber_z", top + 0.5), opened, cfg).allowed


_LO, _HI = Limits().gripper_window_mm


@pytest.mark.parametrize("z,ok", [
    (1.6, False), (23.0, False), (_LO - 0.1, False), (_LO + 0.1, True), (_HI - 0.1, True),
    (_HI + 0.5, False),
])
def test_gripper_only_at_grab_height(z, ok):
    assert check(CommandAction("gripper_close"), _state(grabber_z=z), CFG).allowed is ok


def test_gate_close_rules():
    assert check(CommandAction("gate_close"), _state(), CFG).allowed
    assert not check(CommandAction("gate_close"), _state(grabber_z=10.0), CFG).allowed
    not_retracted = _flags(_state(), grabber_parked=False)
    assert not check(CommandAction("gate_close"), not_retracted, CFG).allowed
    unknown = _flags(_state(), grabber_parked=None)
    verdict = check(CommandAction("gate_close"), unknown, CFG)
    assert verdict.allowed and verdict.warnings


def test_gate_open_refused_without_ll_vacuum():
    assert not check(CommandAction("gate_open"), _flags(_state(), ll_vacuum_ok=False), CFG).allowed


def test_unreadable_grabber_blocks_everything():
    state = _state()
    state = replace(state, positions={**state.positions, "grabber_z": None})
    assert not check(AxisMove("ll_z", 144.0), state, CFG).allowed
    assert not check(CommandAction("gate_open"), state, CFG).allowed


def test_moving_axis_blocks():
    state = _state()
    state = replace(state, moving={**state.moving, "ll_rot": True})
    assert not check(AxisMove("ll_z", 144.0), state, CFG).allowed


def test_soft_limits():
    state = _state()
    state = replace(state, soft_limits={**state.soft_limits, "ll_z": (130.0, 145.0)})
    assert not check(AxisMove("ll_z", 146.0), state, CFG).allowed
    state = replace(state, soft_limits={**state.soft_limits, "ll_z": None})
    verdict = check(AxisMove("ll_z", 144.0), state, CFG)
    assert verdict.allowed and any("soft limits" in w for w in verdict.warnings)


def test_grabber_rotation_refused_near_the_peg():
    assert not check(AxisMove("grabber_rot", 5.0), _state(grabber_z=27.0), CFG).allowed
    assert check(AxisMove("grabber_rot", 5.0), _state(), CFG).allowed


def test_unknown_axis_and_command():
    assert not check(AxisMove("detector", 1.0), _state(), CFG).allowed
    assert not check(CommandAction("vent"), _state(), CFG).allowed


def test_theta_reaches_the_logged_exchange_angle_in_one_move():
    from lightfall_endstation_7011.exchange.config import CHAMBER_HINTS

    target = CHAMBER_HINTS["theta"]["value"]
    assert check(AxisMove("theta", target), _state(theta=0.0), CFG).allowed
    assert check(AxisMove("theta", 0.0), _state(theta=target), CFG).allowed


@pytest.mark.parametrize("rot,ok", [
    (-270.0, True), (90.0, True), (-269.5, True), (-180.0, True),  # face A, A mod 360, B
    (-268.06, True), (-271.9, True),  # 2026-12-17: face A passed the flange at -268.06
    (-90.0, False), (0.0, False), (-265.0, False), (-267.4, False), (-272.6, False),
])
def test_grabber_rises_only_at_a_face_exchange_angle(rot, ok):
    verdict = check(AxisMove("grabber_z", 20.0), _state(ll_rot=rot), CFG)
    assert verdict.allowed is ok
    if not ok:
        assert any("exchange angle" in v for v in verdict.violations)


def test_grabber_may_always_lower_whatever_the_angle():
    assert check(AxisMove("grabber_z", 23.0), _state(ll_rot=-90.0, grabber_z=24.0), CFG).allowed


def test_grabber_rise_refused_when_dock_rotation_unreadable():
    verdict = check(AxisMove("grabber_z", 20.0), _state(ll_rot=None), CFG)
    assert not verdict.allowed


def test_step_limit_slack_absorbs_readback_noise():
    # ll_z max_step 15: a 15.00005 step from a noisy readback passes, 15.01 does not
    assert check(AxisMove("ll_z", 144.6 - 15.00005), _state(), CFG).allowed
    assert not check(AxisMove("ll_z", 144.6 - 15.01), _state(), CFG).allowed


# --- face changes with a peg possibly held (hole 4, face B; 2026-12-18) ---------------

def _closed(state):
    return _flags(state, gripper_open_cmd=False)


def test_face_change_over_axis_refused_with_gripper_closed():
    st = _closed(_state(ll_z=126.8, ll_rot=-268.5))
    verdict = check(AxisMove("ll_rot", -180.0), st, CFG)
    assert not verdict.allowed
    assert any("dock clear" in v for v in verdict.violations)


def test_face_change_refused_when_gripper_command_unreadable():
    st = _flags(_state(ll_z=126.8, ll_rot=-268.5), gripper_open_cmd=None)
    assert not check(AxisMove("ll_rot", -180.0), st, CFG).allowed


def test_face_change_at_clear_position_allowed_with_peg():
    st = _closed(_state(ll_z=6.0, ll_rot=-268.5))
    assert check(AxisMove("ll_rot", -180.0), st, CFG).allowed


def test_face_change_over_axis_allowed_with_gripper_open():
    # empty grabber: the slot view (-180) at a hole is routine
    assert check(AxisMove("ll_rot", -180.0), _state(ll_z=133.1, ll_rot=-268.5), CFG).allowed


@pytest.mark.parametrize("cur,target", [(-268.5, -271.7), (-271.7, -268.485),
                                        (-180.0, -176.5), (-176.0, -181.5), (90.0, 88.0)])
def test_rotation_sweeps_at_one_face_allowed_with_peg_over_axis(cur, target):
    st = _closed(_state(ll_z=126.8, ll_rot=cur))
    assert check(AxisMove("ll_rot", target), st, CFG).allowed


def test_leaving_a_face_by_more_than_the_hold_tolerance_refused_with_peg():
    st = _closed(_state(ll_z=126.8, ll_rot=-270.0))
    assert not check(AxisMove("ll_rot", -262.0), st, CFG).allowed
