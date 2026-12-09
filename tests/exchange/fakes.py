"""Fakes for the commissioning loop: hardware and a scripted operator."""
from __future__ import annotations

from dataclasses import dataclass, field

from lightfall_endstation_7011.exchange.approval import ApprovalRequest, ApprovalResult
from lightfall_endstation_7011.exchange.interlocks import MachineState


def parked_state(**positions) -> MachineState:
    pos = {"ll_z": 144.6, "ll_rot": -90.0, "grabber_rot": 0.0, "grabber_z": 1.6, "theta": 0.0}
    pos.update(positions)
    return MachineState(
        positions=pos,
        moving={k: False for k in pos},
        flags={"gripper_open_cmd": True, "gate_open": False, "gate_closed": True,
               "transfer_arm_retracted": True, "ll_vacuum_ok": True},
        soft_limits={k: (-1000.0, 1000.0) for k in pos},
    )


@dataclass
class FakeIO:
    state: MachineState = field(default_factory=parked_state)
    moves: list[tuple[str, float]] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    fail_moves: bool = False
    overshoot: float = 0.0
    on_snapshot: list = field(default_factory=list)  # callables run before each snapshot

    def snapshot(self) -> MachineState:
        if self.on_snapshot:
            self.on_snapshot.pop(0)(self)
        return self.state

    def move(self, axis: str, target: float, timeout: float) -> float:
        if self.fail_moves:
            raise RuntimeError("following error")
        self.moves.append((axis, target))
        final = target + self.overshoot
        self.state = MachineState(
            positions={**self.state.positions, axis: final},
            moving=self.state.moving,
            flags=self.state.flags,
            soft_limits=self.state.soft_limits,
        )
        return final

    def command(self, key: str) -> None:
        self.commands.append(key)

    preflight_report: dict = field(default_factory=lambda: healthy_preflight())

    def preflight(self) -> dict:
        return self.preflight_report


def healthy_preflight() -> dict:
    from lightfall_endstation_7011.exchange.config import AXES, COMMANDS, FLAGS

    return {
        "catalog_connected": True,
        "axes": {k: {"record": a.record, "resolved": True, "position": 1.0,
                     "soft_limits": (0.0, 200.0), "write_access": True}
                 for k, a in AXES.items()},
        "flags": {k: {"pv": pv, "value": True} for k, pv in FLAGS.items()},
        "commands": {k: {"pv": c.pv, "write_access": True} for k, c in COMMANDS.items()},
    }


@dataclass
class ScriptedOperator:
    """Answers dialogs from a queue of (decision, feedback); records what was asked."""

    answers: list[tuple[str, str]] = field(default_factory=list)
    asked: list[ApprovalRequest] = field(default_factory=list)

    async def ask(self, request: ApprovalRequest, timeout: float) -> ApprovalResult:
        self.asked.append(request)
        decision, feedback = self.answers.pop(0)
        return ApprovalResult(decision, feedback)
