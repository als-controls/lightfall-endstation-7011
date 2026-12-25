"""Pure interlock rules: may this action run from this machine state?

The rules encode the crash risks we know about and refuse anything they cannot
evaluate. They are deliberately the *only* gate between a proposal and the approval
dialog: an action that fails here is never shown to the operator as approvable.

Blocking problems are ``violations``; things the operator should weigh but that do not
block (an unreadable EPS flag, a soft check) are ``warnings`` shown in the dialog.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from lightfall_endstation_7011.exchange.config import ExchangeConfig


@dataclass(frozen=True)
class MachineState:
    """A snapshot of what the interlocks need. ``None`` = could not be read."""

    positions: dict[str, float | None]
    moving: dict[str, bool | None] = field(default_factory=dict)
    flags: dict[str, bool | None] = field(default_factory=dict)
    soft_limits: dict[str, tuple[float, float] | None] = field(default_factory=dict)


@dataclass(frozen=True)
class AxisMove:
    axis: str
    target: float


@dataclass(frozen=True)
class CommandAction:
    command: str


Action = AxisMove | CommandAction


@dataclass(frozen=True)
class Verdict:
    violations: tuple[str, ...]
    warnings: tuple[str, ...]

    @property
    def allowed(self) -> bool:
        return not self.violations


def check(action: Action, state: MachineState, config: ExchangeConfig) -> Verdict:
    violations: list[str] = []
    warnings: list[str] = []
    lim = config.limits

    grabber_z = state.positions.get("grabber_z")
    if grabber_z is None:
        violations.append("grabber Z is unreadable; nothing may move until it reads back")
        return Verdict(tuple(violations), tuple(warnings))

    busy = [k for k, v in state.moving.items() if v]
    if busy:
        violations.append(f"axis still moving: {', '.join(sorted(busy))}")
    unknown_motion = [k for k, v in state.moving.items() if v is None]
    if unknown_motion:
        warnings.append(f"motion state unreadable for: {', '.join(sorted(unknown_motion))}")

    grabber_clear = grabber_z <= lim.grabber_clearance_mm

    if isinstance(action, AxisMove):
        axis = config.axes.get(action.axis)
        if axis is None:
            violations.append(f"unknown axis {action.axis!r}")
            return Verdict(tuple(violations), tuple(warnings))
        current = state.positions.get(action.axis)
        if current is None:
            violations.append(f"{axis.label} is unreadable")
            return Verdict(tuple(violations), tuple(warnings))
        delta = action.target - current

        if abs(delta) > axis.max_step + lim.step_slack:
            violations.append(
                f"{axis.label}: step {delta:+.3f} {axis.units} exceeds the commissioning "
                f"limit of {axis.max_step} {axis.units}; split it into smaller moves"
            )
        limits = state.soft_limits.get(action.axis)
        if limits is not None:
            lo, hi = limits
            if lo < hi and not lo <= action.target <= hi:
                violations.append(
                    f"{axis.label}: target {action.target} is outside the motor soft limits "
                    f"[{lo}, {hi}]; hitting limits is the suspected cause of lost repeatability"
                )
        else:
            warnings.append(f"{axis.label}: soft limits unreadable")

        if action.axis in ("ll_z", "ll_rot") and not grabber_clear:
            violations.append(
                f"the dock may only move with the grabber at or below "
                f"{lim.grabber_clearance_mm} mm (grabber Z is {grabber_z:.3f})"
            )
        if action.axis == "ll_rot":
            violations += _face_change_rule(current, action.target, state, config)
        if action.axis == "theta" and not grabber_clear:
            violations.append(
                f"theta may only turn with the grabber at or below "
                f"{lim.grabber_clearance_mm} mm (grabber Z is {grabber_z:.3f})"
            )
        if action.axis == "grabber_z":
            violations += _grabber_z_rules(current, action.target, state, config)
        if action.axis == "grabber_rot" and grabber_z > lim.grabber_approach_mm:
            violations.append(
                "grabber rotation is refused while the grabber is near or in the LL holder"
            )

    elif isinstance(action, CommandAction):
        if action.command not in config.commands:
            violations.append(f"unknown command {action.command!r}")
            return Verdict(tuple(violations), tuple(warnings))
        if action.command in ("gripper_open", "gripper_close"):
            lo, hi = lim.gripper_window_mm
            if not lo <= grabber_z <= hi:
                violations.append(
                    f"the gripper may only be operated at the grab height "
                    f"({lo}-{hi} mm); grabber Z is {grabber_z:.3f}"
                )
        if action.command == "gate_close":
            if not grabber_clear:
                violations.append(
                    f"the gate may only close with the grabber at or below "
                    f"{lim.grabber_clearance_mm} mm (grabber Z is {grabber_z:.3f})"
                )
            parked = state.flags.get("grabber_parked")
            if parked is False:
                violations.append("EPS reports the grabber is NOT parked")
            elif parked is None:
                warnings.append("grabber-parked flag unreadable")
        if action.command == "gate_open":
            vac = state.flags.get("ll_vacuum_ok")
            if vac is False:
                violations.append("EPS reports load-lock vacuum is not OK")
            elif vac is None:
                warnings.append("load-lock vacuum flag unreadable")
    else:  # pragma: no cover - typing guard
        violations.append(f"unsupported action {action!r}")

    return Verdict(tuple(violations), tuple(warnings))


def _grabber_z_rules(
    current: float, target: float, state: MachineState, config: ExchangeConfig
) -> list[str]:
    lim = config.limits
    out: list[str] = []
    near = max(current, target) > lim.grabber_approach_mm
    if near and abs(target - current) > lim.grabber_fine_step_mm + lim.step_slack:
        out.append(
            f"above {lim.grabber_approach_mm} mm the grabber moves in steps of at most "
            f"{lim.grabber_fine_step_mm} mm (requested {target - current:+.3f})"
        )
    if target > current and target > lim.grabber_clearance_mm:
        out += _exchange_angle_rule(state, config)
    if target > lim.grabber_ll_max_mm:
        if not lim.chamber_enabled:
            out.append(
                f"grabber Z above {lim.grabber_ll_max_mm} mm enters the chamber; the chamber "
                "leg is not enabled yet"
            )
        elif state.flags.get("gate_open") is not True:
            out.append("the grabber may only enter the chamber with VVR1104 confirmed open")
    return out


def _angle_diff(a: float, b: float) -> float:
    """Smallest absolute difference between two angles in degrees (mod 360)."""
    return abs((a - b + 180.0) % 360.0 - 180.0)


def _face_change_rule(current: float, target: float, state: MachineState,
                      config: ExchangeConfig) -> list[str]:
    """With a peg possibly on the grabber, turn the dock between faces only when clear."""
    lim = config.limits
    if state.flags.get("gripper_open_cmd") is True:
        return []
    tol = lim.face_hold_tol_deg
    for a in lim.face_exchange_angles.values():
        if _angle_diff(current, a) <= tol and _angle_diff(target, a) <= tol:
            return []  # staying at one face (rotation sweeps, re-approaches)
    ll_z = state.positions.get("ll_z")
    if ll_z is not None and ll_z <= lim.dock_clear_ll_z_mm:
        return []
    held = ("the gripper is commanded closed" if state.flags.get("gripper_open_cmd") is False
            else "the gripper command is unreadable")
    where = "unreadable" if ll_z is None else f"{ll_z:.3f}"
    return [
        f"{held}, so a peg may be on the grabber: the dock may only turn more than "
        f"{tol:g} deg away from a face exchange angle with LL Z at or below "
        f"{lim.dock_clear_ll_z_mm} (dock clear of the grabber axis); LL Z is {where}. "
        "Move the dock clear first, change face there, then bring it back"
    ]


def _exchange_angle_rule(state: MachineState, config: ExchangeConfig) -> list[str]:
    """Raising the grabber out of park needs a face pointing down at it."""
    lim = config.limits
    rot = state.positions.get("ll_rot")
    if rot is None:
        return ["dock rotation is unreadable; the grabber may not rise out of park"]
    if any(_angle_diff(rot, a) <= lim.exchange_angle_tol_deg
           for a in lim.face_exchange_angles.values()):
        return []
    angles = ", ".join(f"face {k} {v:g}" for k, v in sorted(lim.face_exchange_angles.items()))
    return [
        f"the grabber may only rise above {lim.grabber_clearance_mm} mm with the dock at a "
        f"face exchange angle ({angles}, within {lim.exchange_angle_tol_deg:g} deg mod 360); "
        f"dock rotation is {rot:.3f}"
    ]
