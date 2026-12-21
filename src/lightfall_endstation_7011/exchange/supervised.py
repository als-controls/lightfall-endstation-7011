"""Supervised runs: one operator approval for a whole exchange task.

The operator approves a run once ("hole 4 -> hole 1"). While it is active, the agent's
motor queues and parked rotation sweeps in the LL steps run without approval or verdict
dialogs. Nothing else is relaxed: every move is still checked against the interlocks on
fresh readings, read back, observed by the camera and guarded. EPS commands (gripper,
gate) stay one approval each, or are done by hand.

What happens when something goes wrong is decided here, in code, not by the agent:

- **emergency stop** (latched; only the operator resets it on the panel): a readback that
  misses its target, a deflection step trip (new contact or a snag), or the camera itself
  having moved (zoom, fixed chamber region). Agreed with Ron 2026-12-18; refined 2026-12-21
  (decision 1a: the roll check alone only pauses).
- **pause** (the run stops; the operator approves a resume): anything else that stops a
  queue: an interlock refusal, a hardware error, the total deflection limit, a grabber
  height mismatch, the roll check alone, no camera, a sweep crossing more than
  ``supervised_sweep_tolerance_deg`` from the proven angle (decision 2), a gripper the
  camera does not see in the state the next step needs, the run's time limit, or an
  emergency stop tripped by anyone.
- **mandatory pause**: after the grabber seats on a peg in ``approach`` (decision 3, "just
  the grip"); ``extract`` is refused until the operator has resumed.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

ACTIVE, PAUSED, ENDED = "active", "paused", "ended"

# What a queue record means for the run.
ESTOP, PAUSE, REACHED = "estop", "pause", "reached"


@dataclass
class SupervisedRun:
    task: str
    max_minutes: float
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    started: float = field(default_factory=time.time)
    state: str = ACTIVE
    pause_reason: str = ""
    awaiting_grip: bool = False  # mandatory pause after seating; extract refused until resumed
    moves: int = 0
    pauses: list[dict[str, Any]] = field(default_factory=list)
    estops: list[dict[str, Any]] = field(default_factory=list)

    @property
    def expired(self) -> bool:
        return time.time() - self.started > self.max_minutes * 60.0

    def pause(self, reason: str, kind: str = PAUSE) -> None:
        self.state = PAUSED
        self.pause_reason = reason
        entry = {"t": time.time(), "reason": reason}
        (self.estops if kind == ESTOP else self.pauses).append(entry)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "task": self.task, "state": self.state,
            "pause_reason": self.pause_reason, "awaiting_grip": self.awaiting_grip,
            "moves": self.moves, "pauses": len(self.pauses), "estops": len(self.estops),
            "minutes": round((time.time() - self.started) / 60.0, 1),
            "max_minutes": self.max_minutes,
        }


def classify(record: dict[str, Any], guard_kind: str | None, guard_reason: str | None,
             estop_guard_kinds: frozenset[str]) -> tuple[str | None, str | None]:
    """What one executed (or refused) queue record means for a supervised run.

    Returns ``(ESTOP | PAUSE | REACHED | None, reason)``; None means carry on."""
    if record.get("estop"):
        why = record.get("error") or "; ".join(record.get("violations", []))
        return PAUSE, f"emergency stop: {why}"
    if record.get("decision") == "refused":
        return PAUSE, "refused by the interlocks: " + "; ".join(record.get("violations", []))
    if record.get("decision") != "approved":
        return PAUSE, f"not executed: {record.get('decision')}"
    if record.get("reached") is False:
        return ESTOP, "readback missed the target"
    if record.get("error"):
        return PAUSE, f"hardware error: {record['error']}"
    if guard_kind is None:
        return None, None
    if guard_kind == "reached":
        return REACHED, guard_reason
    if guard_kind in estop_guard_kinds:
        return ESTOP, f"guard: {guard_reason}"
    return PAUSE, f"guard: {guard_reason}"


def sweep_mismatch(crossings: list[float], goal: float | None,
                   tolerance_deg: float) -> str | None:
    """Pause reason when a supervised sweep does not confirm the angle it finishes at."""
    if goal is None:
        return None
    if not crossings:
        return (f"the sweep found no crossing of the target, so the camera cannot confirm "
                f"the finish angle {goal:.3f}")
    nearest = min(crossings, key=lambda c: abs(c - goal))
    if abs(nearest - goal) > tolerance_deg:
        return (f"the sweep's crossing {nearest:.3f} is {abs(nearest - goal):.2f} deg from "
                f"the finish angle {goal:.3f} (limit {tolerance_deg:g} deg)")
    return None
