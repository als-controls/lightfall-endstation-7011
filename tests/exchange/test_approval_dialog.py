import asyncio
import threading

from PySide6.QtCore import Qt

from lightfall_endstation_7011.exchange.approval import ApprovalRequest
from lightfall_endstation_7011.exchange.approval_dialog import (
    DialogApprover,
    ExchangeApprovalDialog,
)

REQ = ApprovalRequest(
    kind="move", title="Move Dock horizontal (LL Z)", step="Align (align_slot)",
    lines=("Dock horizontal: 144.600 → 144.400 mm (-0.200)",),
    expect="Slot centred", warnings=("soft limits unreadable",),
)


def test_reject_is_the_default_button(qtbot):
    dialog = ExchangeApprovalDialog(REQ)
    qtbot.addWidget(dialog)
    assert dialog.no_button.isDefault() and not dialog.yes_button.isDefault()


def test_approve_with_feedback(qtbot):
    dialog = ExchangeApprovalDialog(REQ)
    qtbot.addWidget(dialog)
    dialog.feedback.setPlainText("go a bit further next time")
    qtbot.mouseClick(dialog.yes_button, Qt.MouseButton.LeftButton)
    result = dialog.result_value()
    assert result.decision == "approved" and result.feedback == "go a bit further next time"


def test_outcome_labels(qtbot):
    dialog = ExchangeApprovalDialog(ApprovalRequest("outcome", "Did it?", "s", ("x",)))
    qtbot.addWidget(dialog)
    qtbot.mouseClick(dialog.no_button, Qt.MouseButton.LeftButton)
    assert dialog.result_value().decision == "not_ok"


def _ask_in_thread(approver, timeout):
    out = {}

    def worker():
        out["result"] = asyncio.run(approver.ask(REQ, timeout))

    t = threading.Thread(target=worker)
    t.start()
    return t, out


def test_dialog_approver_round_trip(qtbot):
    approver = DialogApprover(parent_getter=lambda: None)
    thread, out = _ask_in_thread(approver, timeout=10)
    qtbot.waitUntil(lambda: len(approver._open) == 1, timeout=5000)
    dialog = next(iter(approver._open))
    qtbot.mouseClick(dialog.yes_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not thread.is_alive(), timeout=5000)
    assert out["result"].decision == "approved"


def test_dialog_approver_timeout_rejects(qtbot):
    approver = DialogApprover(parent_getter=lambda: None)
    thread, out = _ask_in_thread(approver, timeout=0.3)
    qtbot.waitUntil(lambda: not thread.is_alive(), timeout=5000)
    assert out["result"].decision == "timeout"
    qtbot.waitUntil(lambda: len(approver._open) == 0, timeout=5000)
