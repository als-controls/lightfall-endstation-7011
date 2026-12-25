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

from lightfall_endstation_7011.exchange import supervised as sup
from lightfall_endstation_7011.exchange.approval import ApprovalRequest, ApprovalResult, Approver
from lightfall_endstation_7011.exchange.config import (
    CHAMBER_HINTS,
    FACE_EXCHANGE_ANGLES,
    HOLE_PITCH_MM,
    LL_ROT_BACKLASH_DEG,
    LL_ROT_MIN_OVERTRAVEL_DEG,
    SLOT_HINTS,
    ExchangeConfig,
)
from lightfall_endstation_7011.exchange.estop import ESTOP, EmergencyStop, EStopState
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
from lightfall_endstation_7011.exchange.vision_service import (
    GuardSpec,
    QueueGuard,
    classify_guard,
    summary_line,
)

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
    if record.get("estop"):
        why = record.get("error") or "; ".join(record.get("violations", []))
        return f"emergency stop: {why}"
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
        estop: EmergencyStop | None = None,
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
        # Emergency stop (Sample Transfer panel): latched -> every action is refused and
        # a running queue/sweep ends at its next action. Trips and resets are journaled.
        self.estop = estop or ESTOP
        self.estop.add_listener(self._on_estop)
        # Supervised run (one operator approval for a whole task), see supervised.py.
        self.supervised: sup.SupervisedRun | None = None

    def _on_estop(self, state: EStopState, event: str) -> None:
        self.journal.write("estop", event=event, **state.as_dict())
        run = self.supervised
        if event == "trip" and run is not None and run.state == sup.ACTIVE:
            kind = sup.ESTOP if state.source == "supervised" else sup.PAUSE
            run.pause(f"emergency stop ({state.source or 'unknown'}): {state.reason}", kind)
            self.journal.write("supervised", event="paused", run_id=run.id,
                               reason=run.pause_reason, estop=True)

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
            "hole_pitch_mm": HOLE_PITCH_MM,
            "ll_rot_backlash_deg": LL_ROT_BACKLASH_DEG,
            "ll_rot_min_overtravel_deg": LL_ROT_MIN_OVERTRAVEL_DEG,
            "face_exchange_angles": FACE_EXCHANGE_ANGLES,
            "chamber_hints": CHAMBER_HINTS,
            "emergency_stop": self.estop.state().as_dict(),
            "supervised": self.supervised.as_dict() if self.supervised else None,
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
                      teach_rotation_ref: str | None = None,
                      note: str = "", teach_zoom_ref: bool = False) -> dict[str, Any]:
        """Grab a cam-LL frame and measure; optionally teach a baseline, a hole template
        or a rotation reference (per face and hole, e.g. ``face_a.hole2``; ``note`` says
        what was in the hole and how the angle was approached)."""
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
                                                      teach_rotation_ref, state, note)
                self.journal.write("vision_rotation_ref", **out["rotation_ref"])
            if teach_zoom_ref:
                out["zoom_ref"] = await self._run(self.vision.teach_zoom_ref, state, note)
                self.journal.write("vision_zoom_ref", **out["zoom_ref"])
            out["observation"] = await self._run(
                self.vision.observe, state, label, state.flags.get("gripper_open_cmd"))
            return out

    async def _observe_after(self, label: str, state: MachineState,
                             before: dict[str, float] | None = None,
                             settle: bool = False) -> dict[str, Any] | None:
        """Camera observation after an action; ``settle``: wait until the image has
        settled (judged from the frames, against the ``before`` metrics)."""
        if self.vision is None:
            return None
        try:
            settled = getattr(self.vision, "observe_settled", None)
            if settle and settled is not None:
                return await self._run(settled, state, label,
                                       state.flags.get("gripper_open_cmd"), before)
            return await self._run(self.vision.observe, state, label,
                                   state.flags.get("gripper_open_cmd"))
        except Exception as exc:  # noqa: BLE001 - a camera problem must not lose the record
            return {"error": str(exc)}

    async def _metrics_before(self, state: MachineState) -> dict[str, float] | None:
        grab = getattr(self.vision, "metrics_now", None)
        if grab is None:
            return None
        try:
            return await self._run(grab, state)
        except Exception:  # noqa: BLE001 - settle then falls back to the quiet time
            return None

    def procedure_steps(self) -> list[dict]:
        return [s.as_dict() for s in PROCEDURES[self.procedure]]

    def report(self) -> dict[str, Any]:
        return trust_report(self.journal.entries())

    # --- actions ----------------------------------------------------------------------

    async def propose(self, step: str, action: Action, rationale: str) -> dict[str, Any]:
        async with self._lock:
            return await self._propose(step, action, rationale)

    async def propose_sequence(
        self, items: list[SequenceItem], guard: Guard | None = None, batch: bool = False,
        supervised: bool = False,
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

        ``supervised=True``: inside an active supervised run (:meth:`start_supervised`),
        no dialogs at all; motor moves in ``config.supervised_steps`` only. Each item is
        still interlock-checked, read back, observed and guarded (a default camera guard
        when none is given), and journaled as it runs. A missed readback, a deflection
        step trip or a moved camera trips the emergency stop; any other problem pauses
        the run (see supervised.py).

        Either way the queue stops at the first item that is refused, rejected, times
        out, fails, misses its target or is marked not as expected, or when ``guard``
        (e.g. a camera check) returns a reason. Nothing else can act on the exchanger
        while the queue runs.
        """
        if not items:
            raise ValueError("empty sequence")
        if len(items) > MAX_SEQUENCE:
            raise ValueError(f"at most {MAX_SEQUENCE} actions per sequence")
        if supervised:
            if batch:
                raise ValueError("choose one approval mode")
            self._check_supervised_queue(items)
            if guard is None and self.vision is not None:
                guard = QueueGuard(GuardSpec())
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
            if supervised:
                reason = await self._run_supervised(items, guard, results)
            elif batch:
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
            "approval": "supervised" if supervised else ("per_step" if batch else "per_action"),
            "completed": sum(1 for r in results
                             if stop_reason(r, need_outcome=not supervised) is None),
            "stopped_at": (len(results) if reason else None),
            "stop_reason": reason,
        }
        if supervised and self.supervised is not None:
            summary["supervised"] = self.supervised.as_dict()
        self.journal.write("sequence", **summary,
                           actions=[{"step": it.step, **_describe(it.action)} for it in items])
        return {**summary, "results": results}

    # --- supervised runs ----------------------------------------------------------------

    async def start_supervised(self, task: str,
                               max_minutes: float | None = None) -> dict[str, Any]:
        """Ask the operator ONCE to approve a supervised run for ``task``."""
        async with self._lock:
            run = self.supervised
            if run is not None and run.state != sup.ENDED:
                raise ValueError(f"a supervised run is already {run.state} ({run.task!r}); "
                                 "end it first")
            refusal = None
            if self.estop.tripped:
                refusal = self.estop.state().message()
            elif self.preflight_result is None or not self.preflight_result.passed:
                refusal = "the pre-run check has not passed this session; run exchange_preflight"
            elif self.vision is None:
                refusal = "a supervised run needs the Load Lock Cam"
            if refusal:
                return {"decision": "refused", "violations": [refusal]}
            limit = self.config.supervised_max_minutes
            minutes = min(float(max_minutes), limit) if max_minutes else limit
            estop_on = ", ".join(sorted(self.config.supervised_estop_guard_kinds))
            lines = (
                f"Task: {task}",
                "Motor queues and parked rotation sweeps in the LL steps run without "
                "approval or verdict dialogs, for at most "
                f"{minutes:g} min. Gripper and gate commands still need you.",
                "Every move is still checked against the interlocks on fresh readings, "
                "read back, observed by the camera and guarded.",
                f"EMERGENCY STOP, automatically: a readback that misses its target; guard "
                f"trips: {estop_on}.",
                "PAUSE (you approve a resume): anything else that stops a queue, a sweep "
                f"more than {self.config.supervised_sweep_tolerance_deg:g} deg from the "
                "proven angle, a gripper the camera does not see as the next step needs, "
                "or any emergency stop.",
                "Mandatory pause: after the grabber seats on a peg, for the grip.",
                "One verdict for the whole run at the end.",
            )
            answer = await self.approver.ask(
                ApprovalRequest(kind="move", title=f"Start a supervised run: {task}",
                                step="supervised run", lines=lines),
                self.config.approval_timeout_s)
            entry = {"event": "start", "task": task, "max_minutes": minutes,
                     "decision": answer.decision, "feedback": answer.feedback}
            if not answer.approved:
                self.journal.write("supervised", **entry)
                return {"decision": answer.decision, "feedback": answer.feedback}
            self.supervised = sup.SupervisedRun(task=task, max_minutes=minutes)
            self.journal.write("supervised", run_id=self.supervised.id, **entry)
            return {"decision": "approved", "feedback": answer.feedback,
                    "run": self.supervised.as_dict()}

    async def resume_supervised(self, note: str = "") -> dict[str, Any]:
        """Ask the operator to resume a paused run (also the grip confirmation)."""
        async with self._lock:
            run = self.supervised
            if run is None or run.state != sup.PAUSED:
                raise ValueError("no paused supervised run")
            if self.estop.tripped:
                return {"decision": "refused", "violations": [self.estop.state().message()]}
            if run.expired:
                return {"decision": "refused", "violations": [
                    f"the run's {run.max_minutes:g} min are up: end it and start a new one"]}
            lines = [f"Task: {run.task}", f"Paused: {run.pause_reason}"]
            if run.awaiting_grip:
                lines.append("Resume only if the gripper is CLOSED on the peg.")
            if note:
                lines.append(f"Agent: {note}")
            answer = await self.approver.ask(
                ApprovalRequest(kind="move", title="Resume the supervised run?",
                                step="supervised run", lines=tuple(lines)),
                self.config.approval_timeout_s)
            self.journal.write("supervised", event="resume", run_id=run.id,
                               decision=answer.decision, feedback=answer.feedback,
                               paused_for=run.pause_reason, awaiting_grip=run.awaiting_grip)
            if answer.approved:
                run.state = sup.ACTIVE
                run.pause_reason = ""
                run.awaiting_grip = False
            return {"decision": answer.decision, "feedback": answer.feedback,
                    "run": run.as_dict()}

    async def end_supervised(self, summary: str = "") -> dict[str, Any]:
        """End the run with ONE operator verdict, applied to every move in it."""
        async with self._lock:
            run = self.supervised
            if run is None or run.state == sup.ENDED:
                raise ValueError("no supervised run to end")
            info = run.as_dict()
            lines = [f"Task: {run.task}",
                     f"{run.moves} moves, {len(run.pauses)} pauses, {len(run.estops)} "
                     f"emergency stops, {info['minutes']:g} min"]
            if summary:
                lines.append(summary)
            answer = await self.approver.ask(
                ApprovalRequest(kind="outcome", title="Did the supervised run go as expected?",
                                step="supervised run", lines=tuple(lines)),
                self.config.approval_timeout_s)
            run.state = sup.ENDED
            self.journal.write("supervised_verdict", run_id=run.id, task=run.task,
                               decision=answer.decision, feedback=answer.feedback,
                               summary=summary, run=run.as_dict())
            return {"decision": answer.decision, "feedback": answer.feedback,
                    "run": run.as_dict()}

    def _check_supervised_queue(self, items: list[SequenceItem]) -> None:
        run = self.supervised
        if run is None or run.state == sup.ENDED:
            raise ValueError("no supervised run: start one with exchange_supervised_start")
        if run.state == sup.PAUSED:
            raise ValueError(f"the supervised run is paused ({run.pause_reason}); the operator "
                             "must approve a resume first")
        if run.expired:
            run.pause(f"the run's {run.max_minutes:g} min are up")
            raise ValueError("the supervised run's time is up: end it and start a new one")
        bad = sorted({it.step for it in items} - self.config.supervised_steps)
        if bad:
            raise ValueError(f"supervised queues are for {sorted(self.config.supervised_steps)}; "
                             f"not for {bad}")
        if any(not isinstance(it.action, AxisMove) for it in items):
            raise ValueError("supervised queues are for motor moves only (EPS commands need "
                             "their own approval)")

    def _supervised_pause(self, reason: str) -> None:
        run = self.supervised
        if run is not None and run.state == sup.ACTIVE:
            run.pause(reason)
            self.journal.write("supervised", event="paused", run_id=run.id, reason=reason)

    def _supervised_trip(self, reason: str) -> None:
        """Emergency stop from a supervised run (the listener pauses the run)."""
        self.estop.trip(f"supervised run: {reason}", source="supervised")

    async def _supervised_preconditions(self, item: SequenceItem) -> str | None:
        run = self.supervised
        if item.step == "extract" and run is not None and run.awaiting_grip:
            return "the grip has not been confirmed: the operator resumes the run after the grip"
        need = {"extract": "closed", "ret_retract": "open"}.get(item.step)
        if need is None or self.vision is None:
            return None
        state = await self._run(self.io.snapshot)
        z = state.positions.get("grabber_z")
        if z is None or z < self.config.gripper_visible_mm:
            return None
        obs = await self._observe_after(f"supervised_{item.step}_gripper_check", state)
        seen = ((obs or {}).get("gripper") or {}).get("state")
        if seen != need:
            return (f"{item.step} needs the gripper {need}; the camera sees "
                    f"{seen or 'no gripper state'}")
        return None

    async def _run_supervised(self, items: list[SequenceItem], guard: Guard | None,
                              results: list[dict[str, Any]]) -> str | None:
        """No dialogs; per-item interlocks/readback/camera/guard; trips or pauses in code."""
        run = self.supervised
        n = len(items)
        for i, item in enumerate(items):  # step-level refusals before anything moves
            record = self._new_record(item.step, item.action, item.rationale, f"{i + 1}/{n}")
            if self._gate(record, item.step, item.action) is None:
                results.append(record)
                reason = stop_reason(record)
                self._supervised_pause(reason)
                return f"supervised run paused: {reason}"
        problem = await self._supervised_preconditions(items[0])
        if problem:
            self._supervised_pause(problem)
            return f"supervised run paused: {problem}"

        reason: str | None = None
        for i, item in enumerate(items):
            if run.state != sup.ACTIVE:  # paused by an emergency stop mid-queue
                return f"supervised run paused: {run.pause_reason}"
            record = self._new_record(item.step, item.action, item.rationale, f"{i + 1}/{n}")
            record.update(approval="supervised", run_id=run.id)
            state = await self._run(self.io.snapshot)
            verdict = check(item.action, state, self.config)
            record["before"] = _positions(state)
            record["warnings"] = list(verdict.warnings)
            if not verdict.allowed:
                record["decision"] = "refused"
                record["violations"] = list(verdict.violations)
            else:
                record["decision"] = "approved"
                await self._execute(record, item.step, item.action)
                run.moves += 1
            guard_kind = guard_reason = None
            if (guard is not None and record["decision"] == "approved"
                    and not record.get("error") and not record.get("estop")):
                guard_reason = await guard(record)
                guard_kind = getattr(guard, "last_kind", None)
                if guard_reason and guard_kind is None:  # a guard without kinds: pause
                    guard_kind = "unclassified"
            self.journal.write("move", **record)
            results.append(record)
            kind, why = sup.classify(record, guard_kind, guard_reason,
                                     self.config.supervised_estop_guard_kinds)
            if kind == sup.ESTOP:
                self._supervised_trip(why)
                return f"EMERGENCY STOP (supervised run): {why}"
            if kind == sup.PAUSE:
                self._supervised_pause(why)
                return f"supervised run paused: {why}"
            if kind == sup.REACHED:
                reason = why
                if item.step == "approach" and why == "reached: seated":
                    run.awaiting_grip = True
                    self._supervised_pause(
                        "grip: the grabber is seated on the peg. Close the gripper (by hand, "
                        "or exchange_propose_command), then the operator resumes the run")
                    reason = "reached: seated; supervised run paused for the grip"
                break
        return reason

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
        if self.estop.tripped:
            record["decision"] = "refused"
            record["estop"] = True
            record["violations"] = [self.estop.state().message()]
            self.journal.write("move", **record)
            return None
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
        if self.estop.tripped:  # tripped while a queue, sweep or dialog was open
            record["estop"] = True
            record["error"] = "not executed: " + self.estop.state().message()
            return None
        before = None
        if self.vision is not None:
            before = await self._metrics_before(await self._run(self.io.snapshot))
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
            if self.estop.tripped:
                record["estop"] = True
                parked_state = None
            if parked_state is None:
                record["error"] = str(exc)
                if self.estop.tripped:
                    record["estop"] = True
                    record["after"] = _positions(await self._run(self.io.snapshot))
                return None
            # Ended on the grabber's lower stop with the parked switch ON: the motor
            # reports failure there by design (Ron, 2026-12-17), so this is a park.
            record["park_stop"] = True
            record["motor_status"] = str(exc)
            record["readback"] = parked_state.positions.get("grabber_z")

        after = await self._run(self.io.snapshot)
        record["after"] = _positions(after)
        lines = [f"Readback: {_fmt_after(action, after, self.config)}"]
        vision = await self._observe_after(f"{step}_{_label(action)}", after, before,
                                           settle=True)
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

    async def rotation_sweep(self, step: str, start: float, stop: float,
                             step_deg: float = 0.5,
                             overtravel_deg: float = LL_ROT_MIN_OVERTRAVEL_DEG,
                             target_dy_px: float = 0.0, rationale: str = "",
                             finish_at: float | str | None = None,
                             supervised: bool = False) -> dict[str, Any]:
        """Parked ll_rot calibration sweep with ONE approval and ONE verdict.

        Ron, 2026-12-17: the dock edge reading depends on the direction ll_rot last moved
        (up to ~1.3 px at the same readback), so the rotation check always sweeps, from
        one side: first an overtravel move to ``start`` minus ``overtravel_deg`` in the
        sweep direction, then every point from ``start`` to ``stop``. Each move is
        interlock-checked on fresh readings (grabber parked), read back and observed once
        the image has settled. Returns the table (readback, settled edge, dy_px against
        the face reference), where dy crosses ``target_dy_px`` and the closest point.
        Ends at the last point, unless ``finish_at`` is given: a readback, or "crossing"
        (the single crossing of ``target_dy_px``; none or several -> no finish move). The
        sweep then goes there under the same approval, approached from the sweep's side:
        first to ``finish_at`` minus max(overtravel_deg, LL_ROT_MIN_OVERTRAVEL_DEG) when
        it lies behind the last point (2026-12-18: a 0.5 deg overtravel was smaller than
        the ~1.2 deg ll_rot backlash and left the dock 0.6 deg short), and reports the
        reading there (``finish``).

        ``supervised=True``: inside an active supervised run, no dialogs. A missed readback
        or a moved camera trips the emergency stop; a refusal, no camera, the dock off
        the axis or the roll check alone pause the run, and so does a finish angle the
        sweep does not confirm (crossing more than ``supervised_sweep_tolerance_deg``
        away, or none).
        """
        if step not in self.config.sweep_steps:
            raise ValueError(f"rotation sweeps are for {sorted(self.config.sweep_steps)}")
        if self.vision is None:
            raise ValueError("a rotation sweep needs the Load Lock Cam")
        if step_deg <= 0 or overtravel_deg < 0:
            raise ValueError("step_deg must be > 0 and overtravel_deg >= 0")
        if isinstance(finish_at, str) and finish_at != "crossing":
            raise ValueError('finish_at must be a readback or "crossing"')
        if start == stop:
            raise ValueError("start and stop must differ")
        direction = 1.0 if stop > start else -1.0
        n = int(abs(stop - start) / step_deg + 1e-9)
        points = [round(start + direction * k * step_deg, 4) for k in range(n + 1)]
        if abs(points[-1] - stop) > 1e-6:
            points.append(float(stop))
        pre = round(start - direction * overtravel_deg, 4)
        targets = ([("overtravel", pre)] if overtravel_deg > 0 else []) + \
            [("point", t) for t in points]
        n_finish = 0 if finish_at is None else 2
        if len(targets) + n_finish > MAX_SEQUENCE:
            raise ValueError(f"{len(targets) + n_finish} moves; at most {MAX_SEQUENCE} per "
                             "sweep (larger step_deg or a narrower range)")
        side = "negative" if direction > 0 else "positive"
        finish_over = max(overtravel_deg, LL_ROT_MIN_OVERTRAVEL_DEG)
        run = None
        if supervised:
            run = self.supervised
            if run is None or run.state != sup.ACTIVE:
                raise ValueError("no active supervised run" + (
                    f" (paused: {run.pause_reason})" if run and run.state == sup.PAUSED else ""))
            if run.expired:
                run.pause(f"the run's {run.max_minutes:g} min are up")
                raise ValueError("the supervised run's time is up: end it and start a new one")
        camera_spec = GuardSpec(max_deflection_mm=None, max_deflection_step_mm=None,
                                max_grabber_error_mm=None)

        async with self._lock:
            first = AxisMove("ll_rot", targets[0][1])
            gate_record = self._new_record(step, first, rationale, f"1/{len(targets)}")
            step_info = self._gate(gate_record, step, first)
            if step_info is None:
                return {"decision": "refused", "violations": gate_record["violations"]}
            before = await self._run(self.io.snapshot)
            problem = _not_parked(before, self.config)
            verdict = check(first, before, self.config)
            if problem or not verdict.allowed:
                violations = ([problem] if problem else []) + list(verdict.violations)
                gate_record.update(before=_positions(before), decision="refused",
                                   violations=violations, approval="sweep")
                self.journal.write("move", **gate_record)
                if supervised:
                    self._supervised_pause("sweep refused: " + "; ".join(violations))
                return {"decision": "refused", "violations": violations}

            lines = [
                f"Dock rotation {before.positions.get('ll_rot'):.3f} → "
                + (f"{pre:.3f} (overtravel), then " if overtravel_deg > 0 else "")
                + f"{points[0]:.3f} … {points[-1]:.3f} in {step_deg:g}° steps "
                  f"({len(points)} points, all approached from the {side} side)",
                "Grabber stays parked; each point is observed once the image has settled.",
                *([] if finish_at is None else [
                    "Then to " + (f"the dy = {target_dy_px:+.2f} px crossing"
                                  if finish_at == "crossing" else f"{float(finish_at):.3f}")
                    + f", approached from the {side} side (overtravel "
                      f"{finish_over:g}° first if it lies behind the last point)."]),
                "Each move is still checked against the interlocks on fresh readings; the "
                "sweep stops at the first refusal, error, missed target, camera failure or "
                "if the grabber leaves park. One verdict at the end.",
            ]
            if rationale:
                lines.append(f"Why: {rationale}")
            warnings = list(verdict.warnings)
            if overtravel_deg < LL_ROT_BACKLASH_DEG:
                warnings.append(
                    f"overtravel {overtravel_deg:g}° is less than the ~{LL_ROT_BACKLASH_DEG:g}° "
                    "ll_rot backlash: the first point(s) may not be approached from one side")
            if supervised:
                answer = ApprovalResult("approved", "")
            else:
                answer = await self.approver.ask(
                    ApprovalRequest(kind="move", title=f"Rotation sweep: {len(targets)} moves "
                                    "(one approval)", step=f"{step_info.title} ({step})",
                                    lines=tuple(lines), expect=step_info.expect,
                                    warnings=tuple(warnings)),
                    self.config.approval_timeout_s)
            if not answer.approved:
                gate_record.update(before=_positions(before), decision=answer.decision,
                                   feedback=answer.feedback, approval="sweep")
                self.journal.write("move", **gate_record)
                return {"decision": answer.decision, "feedback": answer.feedback}

            records: list[dict[str, Any]] = []
            table: list[dict[str, Any]] = []
            reason: str | None = None
            total = len(targets) + n_finish
            tripped = False  # supervised: the emergency stop was tripped by this sweep

            async def run_one(kind: str, target: float) -> str | None:
                action = AxisMove("ll_rot", target)
                nonlocal tripped
                record = self._new_record(step, action, f"rotation sweep {kind}",
                                          f"{len(records) + 1}/{total}")
                record["approval"] = "supervised" if supervised else "sweep"
                if run is not None:
                    record["run_id"] = run.id
                if run is not None and run.state != sup.ACTIVE:
                    return f"supervised run paused: {run.pause_reason}"
                state = await self._run(self.io.snapshot)
                record["before"] = _positions(state)
                problem = _not_parked(state, self.config)
                v = check(action, state, self.config)
                record["warnings"] = list(v.warnings)
                if problem or not v.allowed:
                    record["decision"] = "refused"
                    record["violations"] = ([problem] if problem else []) + list(v.violations)
                else:
                    record["decision"] = "approved"
                    if not records:
                        record["feedback"] = answer.feedback
                    await self._execute(record, step, action)
                    if run is not None:
                        run.moves += 1
                records.append(record)
                why = stop_reason(record, need_outcome=False)
                obs = record.get("vision") or {}
                if supervised:
                    g_kind, g_why = (None, None)
                    if record.get("decision") == "approved" and not record.get("error"):
                        g_kind, g_why = classify_guard(obs if obs else None, camera_spec)
                    s_kind, s_why = sup.classify(record, g_kind, g_why,
                                                 self.config.supervised_estop_guard_kinds)
                    if s_kind == sup.ESTOP:
                        table.append(_sweep_row(kind, record, obs))
                        self._supervised_trip(s_why)
                        tripped = True
                        return f"EMERGENCY STOP (supervised run): {s_why}"
                    if s_kind == sup.PAUSE and why is None:
                        why = s_why
                if why is None and "error" in obs:
                    why = f"camera unavailable: {obs['error']}"
                if why is None and not obs.get("dock", {}).get("over_axis"):
                    why = "camera: the dock is not over the grabber axis"
                table.append(_sweep_row(kind, record, obs))
                return why

            for kind, target in targets:
                reason = await run_one(kind, target)
                if reason:
                    break

            analysis = _sweep_analysis([r for r in table if r["kind"] == "point"],
                                       target_dy_px)
            finish: dict[str, Any] | None = None
            if finish_at is not None and reason is None:
                goal = _finish_target(finish_at, analysis.get("crossings", []))
                if goal is None:
                    finish = {"skipped": "no single crossing of the target: choose the angle "
                                         "and approach it from the sweep's side"}
                else:
                    last = table[-1].get("readback")
                    behind = last is None or (goal - last) * direction < 0
                    finish = {"target": goal, "overtravel":
                              round(goal - direction * finish_over, 4) if behind else None}
                    if behind:
                        reason = await run_one("finish_overtravel", finish["overtravel"])
                    if reason is None:
                        reason = await run_one("finish", goal)
                    if reason is None:
                        row = table[-1]
                        finish.update(readback=row.get("readback"), dy_px=row.get("dy_px"),
                                      target_dy_px=target_dy_px)
            executed = [r for r in records
                        if r.get("decision") == "approved" and not r.get("error")]
            outcome = None
            if supervised:
                mismatch = None
                if reason is None and isinstance(finish_at, (int, float)):
                    mismatch = sup.sweep_mismatch(analysis.get("crossings", []),
                                                  float(finish_at),
                                                  self.config.supervised_sweep_tolerance_deg)
                if reason and not tripped:
                    self._supervised_pause(f"sweep stopped: {reason}")
                elif mismatch:
                    self._supervised_pause(mismatch)
                    reason = f"supervised run paused: {mismatch}"
            elif executed:
                out_lines = [_fmt_row(r) for r in table]
                if reason:
                    out_lines.append(f"Sweep STOPPED: {reason}")
                out_lines.append(_fmt_analysis(analysis, target_dy_px))
                if finish is not None:
                    out_lines.append(_fmt_finish(finish))
                v_answer = await self.approver.ask(
                    ApprovalRequest(kind="outcome",
                                    title=f"Did the sweep go as expected? "
                                          f"({len(executed)}/{total} moves ran)",
                                    step=f"{step_info.title} ({step})",
                                    lines=tuple(out_lines), expect=step_info.expect),
                    self.config.approval_timeout_s)
                outcome = v_answer.decision
                for r in executed:
                    r["outcome"] = outcome
                executed[-1]["outcome_feedback"] = v_answer.feedback
                if reason is None and outcome != "ok":
                    reason = f"operator outcome: {outcome}"
            for r in records:
                self.journal.write("move", **r)
            summary = {
                "step": step, "approach_from": side, "direction": direction,
                "start": start, "stop": stop, "step_deg": step_deg,
                "overtravel_deg": overtravel_deg, "target_dy_px": target_dy_px,
                "completed": sum(1 for r in records
                                 if stop_reason(r, need_outcome=not supervised) is None),
                "total": total, "stop_reason": reason, "outcome": outcome,
                "table": table, **analysis,
            }
            if supervised and run is not None:
                summary["approval"] = "supervised"
                summary["supervised"] = run.as_dict()
            if finish is not None:
                summary["finish"] = finish
            self.journal.write("rotation_sweep", **summary)
            return {**summary, "results": records}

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


def _not_parked(state: MachineState, config: ExchangeConfig) -> str | None:
    z = state.positions.get("grabber_z")
    if state.flags.get("grabber_parked") is not True or z is None \
            or z > config.limits.grabber_clearance_mm:
        return f"a rotation sweep needs the grabber parked (grabber Z {z}, parked switch " \
               f"{state.flags.get('grabber_parked')})"
    return None


def _sweep_row(kind: str, record: dict[str, Any], obs: dict[str, Any]) -> dict[str, Any]:
    settle = obs.get("settle", {})
    rot = obs.get("rotation") or {}
    edge = settle.get("edge_mean", obs.get("dock", {}).get("edge_y"))
    row: dict[str, Any] = {
        "kind": kind, "target": record["action"]["target"],
        "readback": (record.get("after") or {}).get("positions", {}).get("ll_rot"),
        "edge_y": None if edge is None else round(float(edge), 3),
        "settled": settle.get("settled"), "settle_s": settle.get("seconds"),
    }
    if edge is not None and "ref_dock_y" in rot:
        row["dy_px"] = round(float(edge) - float(rot["ref_dock_y"]), 2)
        row["face"] = rot.get("face")
    if record.get("decision") != "approved" or record.get("error"):
        row["not_run"] = record.get("error") or "; ".join(record.get("violations", []))
    return row


def _sweep_analysis(rows: list[dict[str, Any]], target: float) -> dict[str, Any]:
    pts = [(r["readback"], r["dy_px"]) for r in rows
           if r.get("dy_px") is not None and r.get("readback") is not None
           and r.get("settled") is not False]
    crossings = [round(pts[0][0], 3)] if pts and pts[0][1] == target else []
    for (a0, y0), (a1, y1) in zip(pts, pts[1:]):
        if y1 == target:  # a point exactly on target counts once
            crossings.append(round(a1, 3))
        elif (y0 - target) * (y1 - target) < 0:
            crossings.append(round(a0 + (target - y0) * (a1 - a0) / (y1 - y0), 3))
    out: dict[str, Any] = {"crossings": crossings}
    if pts:
        a, y = min(pts, key=lambda p: abs(p[1] - target))
        out["closest"] = {"readback": a, "dy_px": y}
    unsettled = [r["target"] for r in rows if r.get("settled") is False]
    if unsettled:
        out["unsettled_points"] = unsettled
    return out


def _finish_target(finish_at: float | str, crossings: list[float]) -> float | None:
    if finish_at == "crossing":
        return float(crossings[0]) if len(crossings) == 1 else None
    return float(finish_at)


def _fmt_finish(f: dict[str, Any]) -> str:
    if "skipped" in f:
        return f"Finish move skipped: {f['skipped']}"
    via = "" if f.get("overtravel") is None else f" via {f['overtravel']:.3f}"
    if f.get("readback") is None:
        return f"Finish at {f['target']:.3f}{via}: not reached"
    dy = "—" if f.get("dy_px") is None else f"{f['dy_px']:+.2f} px"
    return (f"Finished at ll_rot {f['readback']:.3f}{via}: edge {dy} "
            f"(target {f['target_dy_px']:+.2f} px)")


def _fmt_row(r: dict[str, Any]) -> str:
    rb = "—" if r.get("readback") is None else f"{r['readback']:.3f}"
    dy = "—" if r.get("dy_px") is None else f"{r['dy_px']:+.2f} px"
    extra = "" if r.get("settled") is not False else " (NOT settled)"
    if r.get("not_run"):
        extra += f" not run: {r['not_run']}"
    return f"{r['kind']}: ll_rot {rb} → edge {dy}" + extra


def _fmt_analysis(a: dict[str, Any], target: float) -> str:
    cr = ", ".join(f"{c:.3f}" for c in a.get("crossings", [])) or "none"
    close = a.get("closest")
    txt = f"dy = {target:+.2f} px crossed at ll_rot {cr}"
    if close:
        txt += f"; closest point {close['readback']:.3f} ({close['dy_px']:+.2f} px)"
    return txt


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
