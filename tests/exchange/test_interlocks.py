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


@pytest.mark.parametrize("axis,target", [("ll_z", 140.0), ("ll_rot", 0.0), ("theta", 180.0)])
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
])
def test_fine_steps_near_the_peg(current, target, ok):
    assert check(AxisMove("grabber_z", target), _state(grabber_z=current), CFG).allowed is ok


def test_chamber_entry_refused_until_enabled():
    verdict = check(AxisMove("grabber_z", 29.0), _state(grabber_z=28.5), CFG)
    assert not verdict.allowed
    assert any("chamber" in v for v in verdict.violations)


def test_chamber_entry_needs_gate_open_when_enabled():
    cfg = ExchangeConfig(limits=Limits(chamber_enabled=True))
    closed = _state(grabber_z=28.5)
    assert not check(AxisMove("grabber_z", 29.0), closed, cfg).allowed
    opened = _flags(closed, gate_open=True)
    assert check(AxisMove("grabber_z", 29.0), opened, cfg).allowed


@pytest.mark.parametrize("z,ok", [(1.6, False), (23.0, False), (24.6, True), (27.9, True), (29.0, False)])
def test_gripper_only_at_grab_height(z, ok):
    assert check(CommandAction("gripper_close"), _state(grabber_z=z), CFG).allowed is ok


def test_gate_close_rules():
    assert check(CommandAction("gate_close"), _state(), CFG).allowed
    assert not check(CommandAction("gate_close"), _state(grabber_z=10.0), CFG).allowed
    not_retracted = _flags(_state(), transfer_arm_retracted=False)
    assert not check(CommandAction("gate_close"), not_retracted, CFG).allowed
    unknown = _flags(_state(), transfer_arm_retracted=None)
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
