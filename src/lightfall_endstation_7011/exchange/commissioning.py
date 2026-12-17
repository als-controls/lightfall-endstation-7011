"""Commissioning session: propose → interlock → approve → move → confirm → journal.

This is the loop the skill drives. Each action is checked against the interlocks,
shown to the operator, re-checked after approval (the machine may have changed while
the dialog was open), executed, read back, and then the operator is asked whether the
result matched the expectation. Everything lands in the journal, which is what later
automation is justified by.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Any

from lightfall_endstation_7011.exchange.approval import ApprovalRequest, Approver
from lightfall_endstation_7011.exchange.config import (
    CHAMBER_HINTS,
    FACE_EXCHANGE_ANGLES,
    SLOT_HINTS,
    ExchangeConfig,
)
from lightfall_endstation_7011.exchange.hardware import ExchangeIO
from lightfall_endstation_7011.exchange.interlocks import (
    Action,
    AxisMove,
    CommandAction,
    MachineState,
    check,
)
from lightfall_endstation_7011.exchange.journal import Journal, trust_report
from lightfall_endstation_7011.exchange.preflight import PreflightResult, evaluate
from lightfall_endstation_7011.exchange.procedure import PROCEDURES, get_step

Blocking = Callable[..., Awaitable[Any]]


class CommissioningSession:
    def __init__(
        self,
        io: ExchangeIO,
        approver: Approver,
        journal: Journal,
        config: ExchangeConfig | None = None,
        run_blocking: Blocking = asyncio.to_thread,
        procedure: str = "load_from_ll",
    ) -> None:
        self.io = io
        self.approver = approver
        self.journal = journal
        self.config = config or ExchangeConfig()
        self._run = run_blocking
        self.procedure = procedure
        self._lock = asyncio.Lock()  # one action at a time
        self.preflight_result: PreflightResult | None = None

    # --- read-only --------------------------------------------------------------------

    async def status(self) -> dict[str, Any]:
        state = await self._run(self.io.snapshot)
        return {
            "positions": state.positions,
            "moving": state.moving,
            "flags": state.flags,
            "soft_limits": state.soft_limits,
            "units": {k: a.units for k, a in self.config.axes.items()},
            "taught": self.journal.taught(),
            "slot_hints": {h: asdict(s) for h, s in SLOT_HINTS.items()},
            "face_exchange_angles": FACE_EXCHANGE_ANGLES,
            "chamber_hints": CHAMBER_HINTS,
            "notes": [
                "gripper_open_cmd is the COMMANDED state, not a sensor",
                "grabber park is the lower stop (about 4.02 mm since 2026-12-17); grabber_parked "
                "is ON there",
            ],
        }

    async def preflight(self) -> dict[str, Any]:
        """Run the read-only pre-run check; proposals are refused until it passes."""
        result = evaluate(await self._run(self.io.preflight))
        self.preflight_result = result
        self.journal.write("preflight", passed=result.passed, blockers=list(result.blockers),
                           warnings=list(result.warnings))
        return result.as_dict()

    def procedure_steps(self) -> list[dict]:
        return [s.as_dict() for s in PROCEDURES[self.procedure]]

    def report(self) -> dict[str, Any]:
        return trust_report(self.journal.entries())

    # --- actions ----------------------------------------------------------------------

    async def propose(self, step: str, action: Action, rationale: str) -> dict[str, Any]:
        async with self._lock:
            return await self._propose(step, action, rationale)

    async def _propose(self, step: str, action: Action, rationale: str) -> dict[str, Any]:
        record: dict[str, Any] = {"step": step, "action": _describe(action), "rationale": rationale}
        if self.preflight_result is None or not self.preflight_result.passed:
            record["decision"] = "refused"
            record["violations"] = [
                "the pre-run check has not passed this session; run exchange_preflight"
                + (": " + "; ".join(self.preflight_result.blockers)
                   if self.preflight_result else "")
            ]
            return record  # not journaled: it says nothing about the step itself
        step_info = get_step(self.procedure, step)
        if step_info is None:
            record["decision"] = "refused"
            record["violations"] = [f"unknown step {step!r} in {self.procedure}"]
            self.journal.write("move", **record)
            return record
        if not step_info.enabled:
            record["decision"] = "refused"
            record["violations"] = [f"step {step!r} is not enabled yet"]
            self.journal.write("move", **record)
            return record

        before = await self._run(self.io.snapshot)
        verdict = check(action, before, self.config)
        record["before"] = _positions(before)
        record["warnings"] = list(verdict.warnings)
        if not verdict.allowed:
            record["decision"] = "refused"
            record["violations"] = list(verdict.violations)
            self.journal.write("move", **record)
            return record

        answer = await self.approver.ask(
            ApprovalRequest(
                kind="move",
                title=self._title(action),
                step=f"{step_info.title} ({step})",
                lines=(*self._lines(action, before), f"Why: {rationale}"),
                expect=step_info.expect,
                warnings=verdict.warnings,
            ),
            self.config.approval_timeout_s,
        )
        record["decision"] = answer.decision
        record["feedback"] = answer.feedback
        if not answer.approved:
            self.journal.write("move", **record)
            return record

        # The dialog may have been open for minutes: check again on fresh readings.
        recheck_state = await self._run(self.io.snapshot)
        recheck = check(action, recheck_state, self.config)
        if not recheck.allowed:
            record["error"] = "state changed while waiting for approval; not executed"
            record["violations"] = list(recheck.violations)
            self.journal.write("move", **record)
            return record

        try:
            if isinstance(action, AxisMove):
                record["readback"] = await self._run(
                    self.io.move, action.axis, action.target, self.config.move_timeout_s
                )
            else:
                await self._run(self.io.command, action.command)
        except Exception as exc:  # noqa: BLE001 - report every hardware failure
            parked_state = None
            if isinstance(action, AxisMove) and action.axis == "grabber_z":
                parked_state = await self._run(self.io.snapshot)
                if not _on_park_stop(action, parked_state, self.config):
                    parked_state = None
            if parked_state is None:
                record["error"] = str(exc)
                self.journal.write("move", **record)
                return record
            # Ended on the grabber's lower stop with the parked switch ON: the motor
            # reports failure there by design (Ron, 2026-12-17), so this is a park.
            record["park_stop"] = True
            record["motor_status"] = str(exc)
            record["readback"] = parked_state.positions.get("grabber_z")

        after = await self._run(self.io.snapshot)
        record["after"] = _positions(after)
        lines = [f"Readback: {_fmt_after(action, after, self.config)}"]
        if isinstance(action, AxisMove):
            axis = self.config.axes[action.axis]
            final = after.positions.get(action.axis)
            reached = final is not None and abs(final - action.target) <= axis.tolerance
            if not reached and _on_park_stop(action, after, self.config):
                reached = True
                record["park_stop"] = True
            record["reached"] = reached
            if record.get("park_stop"):
                lines.append("Stopped on the grabber's lower stop with the parked switch ON")
            if not reached:
                lines.append(f"Did NOT land within {axis.tolerance} {axis.units} of the target")

        verdict_answer = await self.approver.ask(
            ApprovalRequest(
                kind="outcome",
                title=f"Did it go as expected? {self._title(action)}",
                step=f"{step_info.title} ({step})",
                lines=tuple(lines),
                expect=step_info.expect,
            ),
            self.config.approval_timeout_s,
        )
        record["outcome"] = verdict_answer.decision
        record["outcome_feedback"] = verdict_answer.feedback
        self.journal.write("move", **record)
        return record

    async def teach(self, step: str, key: str, value: Any, note: str = "") -> dict[str, Any]:
        async with self._lock:
            answer = await self.approver.ask(
                ApprovalRequest(
                    kind="teach",
                    title=f"Save {key} = {value}",
                    step=step,
                    lines=(f"{key} = {value}", *( [f"Note: {note}"] if note else [] )),
                    expect="This value will seed the automated procedure.",
                ),
                self.config.approval_timeout_s,
            )
            entry = self.journal.write(
                "teach", step=step, key=key, value=value, note=note,
                approved=answer.approved, decision=answer.decision, feedback=answer.feedback,
            )
            return entry

    def remark(self, step: str, text: str, source: str = "operator") -> dict[str, Any]:
        return self.journal.write("remark", step=step, text=text, source=source)

    # --- formatting -------------------------------------------------------------------

    def _title(self, action: Action) -> str:
        if isinstance(action, AxisMove):
            return f"Move {self.config.axes[action.axis].label}"
        return self.config.commands[action.command].label

    def _lines(self, action: Action, state: MachineState) -> tuple[str, ...]:
        if isinstance(action, AxisMove):
            axis = self.config.axes[action.axis]
            cur = state.positions.get(action.axis)
            return (
                f"{axis.label} ({axis.record}): {cur:.3f} → {action.target:.3f} {axis.units} "
                f"({action.target - cur:+.3f})",
                f"Grabber Z now {state.positions.get('grabber_z'):.3f} mm",
            )
        cmd = self.config.commands[action.command]
        return (f"Write 1 to {cmd.pv}",
                f"Grabber Z now {state.positions.get('grabber_z'):.3f} mm")


def _on_park_stop(action: Action, state: MachineState, config: ExchangeConfig) -> bool:
    """A grabber_z move aimed at or below where the grabber stopped, which is resting
    on its lower stop with the parked switch ON and not moving."""
    if not (isinstance(action, AxisMove) and action.axis == "grabber_z"):
        return False
    final = state.positions.get("grabber_z")
    return (
        final is not None
        and state.flags.get("grabber_parked") is True
        and state.moving.get("grabber_z") is False
        and final <= config.limits.grabber_clearance_mm
        and action.target <= final + config.axes["grabber_z"].tolerance
    )


def _describe(action: Action) -> dict[str, Any]:
    if isinstance(action, AxisMove):
        return {"axis": action.axis, "target": action.target}
    if isinstance(action, CommandAction):
        return {"command": action.command}
    return {"unknown": repr(action)}


def _positions(state: MachineState) -> dict[str, Any]:
    return {"positions": state.positions, "flags": state.flags}


def _fmt_after(action: Action, state: MachineState, config: ExchangeConfig) -> str:
    if isinstance(action, AxisMove):
        axis = config.axes[action.axis]
        val = state.positions.get(action.axis)
        return f"{axis.label} = {val if val is None else f'{val:.3f}'} {axis.units}"
    return ", ".join(f"{k}={v}" for k, v in state.flags.items())
