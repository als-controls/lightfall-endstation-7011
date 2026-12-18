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
from dataclasses import asdict, dataclass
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
from lightfall_endstation_7011.exchange.vision_service import summary_line

Blocking = Callable[..., Awaitable[Any]]
# After each executed queue item: return a reason to stop the queue, or None to go on.
Guard = Callable[[dict[str, Any]], Awaitable[str | None]]

MAX_SEQUENCE = 20


@dataclass(frozen=True)
class SequenceItem:
    step: str
    action: Action
    rationale: str


def stop_reason(record: dict[str, Any], need_outcome: bool = True) -> str | None:
    """Why a queue must stop after this record, or None if it went cleanly.

    ``need_outcome=False``: inside a one-approval queue, before the operator's verdict."""
    decision = record.get("decision")
    if decision == "refused":
        return "refused by the interlocks: " + "; ".join(record.get("violations", []))
    if decision != "approved":
        return f"operator decision: {decision}"
    if record.get("error"):
        return f"hardware error: {record['error']}"
    if record.get("reached") is False:
        return "readback missed the target"
    outcome = record.get("outcome")
    if not need_outcome and outcome is None:
        return None
    if outcome != "ok":
        return f"operator outcome: {outcome}"
    return None


class CommissioningSession:
    def __init__(
        self,
        io: ExchangeIO,
        approver: Approver,
        journal: Journal,
        config: ExchangeConfig | None = None,
        run_blocking: Blocking = asyncio.to_thread,
        procedure: str = "load_from_ll",
        vision: Any = None,
    ) -> None:
        self.io = io
        self.approver = approver
        self.journal = journal
        self.config = config or ExchangeConfig()
        self._run = run_blocking
        self.procedure = procedure
        self._lock = asyncio.Lock()  # one action at a time
        self.preflight_result: PreflightResult | None = None
        # Optional VisionService: when set, every executed action is followed by a
        # camera observation, shown in the outcome dialog and kept in the journal.
        self.vision = vision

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
        result = evaluate(await self._run(self.io.preflight),
                          self.config.manual_commands)
        self.preflight_result = result
        self.journal.write("preflight", passed=result.passed, blockers=list(result.blockers),
                           warnings=list(result.warnings))
        return result.as_dict()

    async def observe(self, label: str = "observe", set_baseline: bool = False,
                      teach_template: str | None = None,
                      teach_rotation_ref: str | None = None) -> dict[str, Any]:
        """Grab a cam-LL frame and measure; optionally teach a baseline, a hole template
        or a face's rotation reference."""
        if self.vision is None:
            raise RuntimeError("no camera configured for this session")
        async with self._lock:
            state = await self._run(self.io.snapshot)
            out: dict[str, Any] = {}
            if set_baseline:
                out["baseline"] = await self._run(self.vision.set_baseline, state)
                self.journal.write("vision_baseline", **out["baseline"])
            if teach_template:
                out["template"] = await self._run(self.vision.teach_template,
                                                  teach_template, state)
                self.journal.write("vision_template", **out["template"])
            if teach_rotation_ref:
                out["rotation_ref"] = await self._run(self.vision.teach_rotation_ref,
                                                      teach_rotation_ref, state)
                self.journal.write("vision_rotation_ref", **out["rotation_ref"])
            out["observation"] = await self._run(
                self.vision.observe, state, label, state.flags.get("gripper_open_cmd"))
            return out

    async def _observe_after(self, label: str, state: MachineState) -> dict[str, Any] | None:
        if self.vision is None:
            return None
        try:
            return await self._run(self.vision.observe, state, label,
                                   state.flags.get("gripper_open_cmd"))
        except Exception as exc:  # noqa: BLE001 - a camera problem must not lose the record
            return {"error": str(exc)}

    def procedure_steps(self) -> list[dict]:
        return [s.as_dict() for s in PROCEDURES[self.procedure]]

    def report(self) -> dict[str, Any]:
        return trust_report(self.journal.entries())

    # --- actions ----------------------------------------------------------------------

    async def propose(self, step: str, action: Action, rationale: str) -> dict[str, Any]:
        async with self._lock:
            return await self._propose(step, action, rationale)

    async def propose_sequence(
        self, items: list[SequenceItem], guard: Guard | None = None, batch: bool = False
    ) -> dict[str, Any]:
        """Run a queue of actions.

        Per action (default): every item goes through the full single-action flow of
        :meth:`propose`: interlocks on fresh readings, approval, execution, readback and
        the operator's verdict.

        ``batch=True`` (one approval per step): allowed only when every item's step is in
        ``config.batch_approval_steps`` (steps the operator promoted on the trust ladder).
        The operator approves the whole queue once and gives one verdict at the end;
        every item is still interlock-checked on fresh readings right before it runs,
        read back, observed by the camera and guarded.

        Either way the queue stops at the first item that is refused, rejected, times
        out, fails, misses its target or is marked not as expected, or when ``guard``
        (e.g. a camera check) returns a reason. Nothing else can act on the exchanger
        while the queue runs.
        """
        if not items:
            raise ValueError("empty sequence")
        if len(items) > MAX_SEQUENCE:
            raise ValueError(f"at most {MAX_SEQUENCE} actions per sequence")
        if batch:
            allowed = self.config.batch_approval_steps
            bad = sorted({it.step for it in items} - allowed)
            if bad:
                raise ValueError(
                    f"one approval per queue is only for the promoted steps {sorted(allowed)}; "
                    f"not for {bad} (use per-action approval)")
            if any(not isinstance(it.action, AxisMove) for it in items):
                raise ValueError("one approval per queue is for motor moves only")
        results: list[dict[str, Any]] = []
        reason: str | None = None
        async with self._lock:
            prime = getattr(guard, "prime", None)
            if prime is not None:  # a "before" observation, so step 1 is checked too
                prime(await self._observe_after("sequence_start",
                                                await self._run(self.io.snapshot)))
            if batch:
                reason = await self._run_batch(items, guard, results)
            else:
                for i, item in enumerate(items):
                    record = await self._propose(item.step, item.action, item.rationale,
                                                 position=f"{i + 1}/{len(items)}")
                    results.append(record)
                    reason = stop_reason(record)
                    if reason is None and guard is not None:
                        reason = await guard(record)
                        if reason:
                            reason = f"guard: {reason}"
                    if reason:
                        break
        summary = {
            "total": len(items),
            "approval": "per_step" if batch else "per_action",
            "completed": sum(1 for r in results if stop_reason(r) is None),
            "stopped_at": (len(results) if reason else None),
            "stop_reason": reason,
        }
        self.journal.write("sequence", **summary,
                           actions=[{"step": it.step, **_describe(it.action)} for it in items])
        return {**summary, "results": results}

    async def _run_batch(self, items: list[SequenceItem], guard: Guard | None,
                         results: list[dict[str, Any]]) -> str | None:
        """One approval for the queue, per-item interlocks/readback/camera, one verdict."""
        n = len(items)
        for i, item in enumerate(items):  # step-level refusals before asking anyone
            record = self._new_record(item.step, item.action, item.rationale, f"{i + 1}/{n}")
            if self._gate(record, item.step, item.action) is None:
                results.append(record)
                return stop_reason(record)

        before = await self._run(self.io.snapshot)
        first = check(items[0].action, before, self.config)
        if not first.allowed:
            record = self._new_record(items[0].step, items[0].action, items[0].rationale,
                                      f"1/{n}")
            record.update(before=_positions(before), decision="refused",
                          violations=list(first.violations), approval="batch")
            self.journal.write("move", **record)
            results.append(record)
            return stop_reason(record)

        steps = sorted({it.step for it in items}, key=[it.step for it in items].index)
        step_info = get_step(self.procedure, steps[0])
        lines = [f"{i + 1}. {self._short(it.action, before)}: {it.rationale}"
                 for i, it in enumerate(items)]
        lines.append("Each move is still checked against the interlocks on fresh readings "
                     "and watched by the camera; the queue stops at the first refusal, "
                     "error, missed target or guard trip. One verdict at the end.")
        answer = await self.approver.ask(
            ApprovalRequest(
                kind="move",
                title=f"Queue of {n} moves (one approval)",
                step=", ".join(steps),
                lines=tuple(lines),
                expect=step_info.expect if step_info else "",
                warnings=first.warnings,
            ),
            self.config.approval_timeout_s,
        )
        if not answer.approved:
            record = self._new_record(items[0].step, items[0].action, items[0].rationale,
                                      f"1/{n}")
            record.update(before=_positions(before), decision=answer.decision,
                          feedback=answer.feedback, approval="batch")
            self.journal.write("move", **record)
            results.append(record)
            return stop_reason(record)

        reason: str | None = None
        summary_lines: list[str] = []
        for i, item in enumerate(items):
            record = self._new_record(item.step, item.action, item.rationale, f"{i + 1}/{n}")
            record["approval"] = "batch"
            state = await self._run(self.io.snapshot)
            verdict = check(item.action, state, self.config)
            record["before"] = _positions(state)
            record["warnings"] = list(verdict.warnings)
            if not verdict.allowed:
                record["decision"] = "refused"
                record["violations"] = list(verdict.violations)
            else:
                record["decision"] = "approved"
                if i == 0:
                    record["feedback"] = answer.feedback
                lines_i = await self._execute(record, item.step, item.action)
                if lines_i is not None:
                    summary_lines.append(f"{i + 1}. " + "; ".join(lines_i))
            results.append(record)
            reason = stop_reason(record, need_outcome=False)
            if reason is None and guard is not None:
                reason = await guard(record)
                if reason:
                    reason = f"guard: {reason}"
            if reason:
                break

        executed = [r for r in results if r.get("decision") == "approved" and not r.get("error")]
        if executed:
            if reason:
                summary_lines.append(f"Queue STOPPED: {reason}")
            verdict_answer = await self.approver.ask(
                ApprovalRequest(
                    kind="outcome",
                    title=f"Did the queue go as expected? ({len(executed)}/{n} moves ran)",
                    step=", ".join(steps),
                    lines=tuple(summary_lines),
                    expect=step_info.expect if step_info else "",
                ),
                self.config.approval_timeout_s,
            )
            for r in executed:
                r["outcome"] = verdict_answer.decision
            executed[-1]["outcome_feedback"] = verdict_answer.feedback
            if reason is None and verdict_answer.decision != "ok":
                reason = f"operator outcome: {verdict_answer.decision}"
        for r in results:
            self.journal.write("move", **r)
        return reason

    def _new_record(self, step: str, action: Action, rationale: str,
                    position: str = "") -> dict[str, Any]:
        record: dict[str, Any] = {"step": step, "action": _describe(action),
                                  "rationale": rationale}
        if position:
            record["sequence_position"] = position
        return record

    def _gate(self, record: dict[str, Any], step: str, action: Action) -> Any:
        """Session/step-level refusals. Returns the step info, or None if refused."""
        if self.preflight_result is None or not self.preflight_result.passed:
            record["decision"] = "refused"
            record["violations"] = [
                "the pre-run check has not passed this session; run exchange_preflight"
                + (": " + "; ".join(self.preflight_result.blockers)
                   if self.preflight_result else "")
            ]
            return None  # not journaled: it says nothing about the step itself
        if isinstance(action, CommandAction) and action.command in self.config.manual_commands:
            record["decision"] = "refused"
            record["violations"] = [
                f"{action.command} is done by hand this session (manual command): ask the "
                "operator to run it and confirm, then record it with exchange_remark"
            ]
            self.journal.write("move", **record)
            return None
        step_info = get_step(self.procedure, step)
        if step_info is None:
            record["decision"] = "refused"
            record["violations"] = [f"unknown step {step!r} in {self.procedure}"]
            self.journal.write("move", **record)
            return None
        if not step_info.enabled:
            record["decision"] = "refused"
            record["violations"] = [f"step {step!r} is not enabled yet"]
            self.journal.write("move", **record)
            return None
        return step_info

    async def _execute(self, record: dict[str, Any], step: str,
                       action: Action) -> list[str] | None:
        """Run an approved action, read back, observe. Fills ``record``; returns the
        lines for the outcome dialog, or None after a hardware error (record["error"])."""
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
                return None
            # Ended on the grabber's lower stop with the parked switch ON: the motor
            # reports failure there by design (Ron, 2026-12-17), so this is a park.
            record["park_stop"] = True
            record["motor_status"] = str(exc)
            record["readback"] = parked_state.positions.get("grabber_z")

        after = await self._run(self.io.snapshot)
        record["after"] = _positions(after)
        lines = [f"Readback: {_fmt_after(action, after, self.config)}"]
        vision = await self._observe_after(f"{step}_{_label(action)}", after)
        if vision is not None:
            record["vision"] = vision
            lines.append(summary_line(vision))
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
        return lines

    async def _propose(
        self, step: str, action: Action, rationale: str, position: str = ""
    ) -> dict[str, Any]:
        record = self._new_record(step, action, rationale, position)
        prefix = f"[{position}] " if position else ""
        step_info = self._gate(record, step, action)
        if step_info is None:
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
                title=prefix + self._title(action),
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

        lines = await self._execute(record, step, action)
        if lines is None:
            self.journal.write("move", **record)
            return record

        verdict_answer = await self.approver.ask(
            ApprovalRequest(
                kind="outcome",
                title=f"{prefix}Did it go as expected? {self._title(action)}",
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

    def _short(self, action: Action, state: MachineState) -> str:
        if isinstance(action, AxisMove):
            axis = self.config.axes[action.axis]
            return f"{axis.label} → {action.target:.3f} {axis.units}"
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


def _label(action: Action) -> str:
    if isinstance(action, AxisMove):
        return f"{action.axis}_{action.target:g}"
    if isinstance(action, CommandAction):
        return action.command
    return "action"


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
