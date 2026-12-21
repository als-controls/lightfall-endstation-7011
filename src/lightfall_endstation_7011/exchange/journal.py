"""Commissioning journal: every proposal, decision, outcome and remark, as JSON lines.

The journal is how trust in the automation is *earned*: each approved move records what
the interlocks said, what Sophie decided, whether the result matched what was expected
(her verdict, not ours), and her feedback. :func:`trust_report` turns that into per-step
evidence for which steps are ready for more automation and which still surprise people.

Taught values (slot-view angles, clear position, ...) are recorded as ``teach`` entries;
the latest one per key wins.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# A step is a candidate for the next automation level after this many consecutive
# approved moves whose outcome the operator confirmed, with no rejection or correction.
PROMOTION_STREAK = 5


@dataclass
class Journal:
    path: Path

    def __post_init__(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, kind: str, **fields: Any) -> dict:
        entry = {"t": time.time(), "kind": kind, **fields}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")
        return entry

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # a torn last line must not hide the rest
        return out

    def taught(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for e in self.entries():
            if e.get("kind") == "teach" and e.get("approved"):
                values[e["key"]] = e["value"]
        return values


def trust_report(entries: list[dict]) -> dict[str, Any]:
    """Per-step evidence: how often moves were refused, rejected, confirmed or corrected."""
    steps: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "proposed": 0, "refused_by_interlock": 0, "rejected": 0, "timed_out": 0,
        "executed": 0, "failed": 0, "outcome_ok": 0, "outcome_not_ok": 0,
        "streak": 0, "feedback": [],
    })
    # Supervised runs: moves carry no per-move verdict; the run's one verdict applies to
    # every move in it (journaled after them as a supervised_verdict entry).
    run_verdicts = {e.get("run_id"): e for e in entries if e.get("kind") == "supervised_verdict"}
    runs = []
    for e in entries:
        if e.get("kind") == "supervised_verdict":
            runs.append({"run_id": e.get("run_id"), "task": e.get("task"),
                         "decision": e.get("decision"), "feedback": e.get("feedback"),
                         "run": e.get("run")})
    for raw in entries:
        e = raw
        if (e.get("kind") == "move" and e.get("approval") == "supervised"
                and e.get("outcome") is None and e.get("run_id") in run_verdicts):
            e = {**e, "outcome": run_verdicts[e["run_id"]].get("decision")}
        if e.get("kind") not in ("move", "remark"):
            continue
        s = steps[e.get("step") or "(no step)"]
        if e["kind"] == "remark":
            if e.get("text"):
                s["feedback"].append(e["text"])
            continue
        s["proposed"] += 1
        decision = e.get("decision")
        if decision == "refused":
            s["refused_by_interlock"] += 1
            continue
        if decision == "rejected":
            s["rejected"] += 1
            s["streak"] = 0
        elif decision == "timeout":
            s["timed_out"] += 1
        if e.get("feedback"):
            s["feedback"].append(e["feedback"])
        if decision != "approved":
            continue
        if e.get("error"):
            s["failed"] += 1
            s["streak"] = 0
            continue
        s["executed"] += 1
        if e.get("outcome") == "ok":
            s["outcome_ok"] += 1
            s["streak"] += 1
        elif e.get("outcome") == "not_ok":
            s["outcome_not_ok"] += 1
            s["streak"] = 0
        if e.get("outcome_feedback"):
            s["feedback"].append(e["outcome_feedback"])
    report = {}
    for step, s in steps.items():
        s["promotion_candidate"] = s["streak"] >= PROMOTION_STREAK
        report[step] = s
    return {"promotion_streak": PROMOTION_STREAK, "steps": report, "supervised_runs": runs}
