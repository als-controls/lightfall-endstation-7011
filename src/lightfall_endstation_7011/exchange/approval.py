"""What the operator is asked, and what they answered.

Three kinds of question, all answered in a modal dialog in Lightfall
(:mod:`.approval_dialog`):

- ``move``: approve or reject one action before it runs;
- ``outcome``: after it ran, did it go as expected? (the operator's verdict is the
  ground truth that builds trust in the automation);
- ``teach``: save a value (a slot-view angle, a clear position) for later automation.

Every answer can carry free-text feedback. A timeout is never an approval.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class ApprovalRequest:
    kind: str  # "move" | "outcome" | "teach"
    title: str
    step: str
    lines: tuple[str, ...]
    expect: str = ""
    warnings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ApprovalResult:
    # move/teach: "approved" | "rejected" | "timeout"; outcome: "ok" | "not_ok" | "timeout"
    decision: str
    feedback: str = ""

    @property
    def approved(self) -> bool:
        return self.decision == "approved"


class Approver(Protocol):
    async def ask(self, request: ApprovalRequest, timeout: float) -> ApprovalResult: ...
