"""Modal approval dialog for exchanger moves, in the style of Lightfall's TrustDialog.

Unlike the TrustDialog (one decision per application per session), this asks for
*every* action, has no "always allow", and treats a timeout as a rejection. It is shown
by the tool itself, so the agent session's permission mode cannot bypass it.

Reject is the default button: pressing Enter never approves a move.
"""
from __future__ import annotations

import asyncio
import html
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from lightfall_endstation_7011.exchange.approval import ApprovalRequest, ApprovalResult

_BUTTONS = {
    "move": ("Approve move", "Reject", "approved", "rejected"),
    "teach": ("Save value", "Discard", "approved", "rejected"),
    "outcome": ("As expected", "Not as expected", "ok", "not_ok"),
}


class ExchangeApprovalDialog(QDialog):
    def __init__(self, request: ApprovalRequest, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        yes_text, no_text, self._yes, self._no = _BUTTONS[request.kind]
        self.setWindowTitle(f"Sample exchange: {request.title}")
        self.setMinimumWidth(460)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

        layout = QVBoxLayout(self)
        header = QLabel(f"<b>{html.escape(request.title)}</b><br>"
                        f"<i>step: {html.escape(request.step)}</i>")
        header.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(header)

        body = "<br>".join(html.escape(line) for line in request.lines)
        details = QLabel(body)
        details.setTextFormat(Qt.TextFormat.RichText)
        details.setWordWrap(True)
        layout.addWidget(details)

        if request.expect:
            expect = QLabel(f"<b>Expect:</b> {html.escape(request.expect)}")
            expect.setTextFormat(Qt.TextFormat.RichText)
            expect.setWordWrap(True)
            layout.addWidget(expect)

        if request.warnings:
            warn = QLabel("<br>".join(f"⚠ {html.escape(w)}" for w in request.warnings))
            warn.setTextFormat(Qt.TextFormat.RichText)
            warn.setWordWrap(True)
            warn.setStyleSheet("color: #b45309;")
            layout.addWidget(warn)

        self.feedback = QPlainTextEdit()
        self.feedback.setPlaceholderText("Feedback for the procedure (optional)")
        self.feedback.setFixedHeight(70)
        layout.addWidget(self.feedback)

        buttons = QDialogButtonBox()
        self.yes_button = buttons.addButton(yes_text, QDialogButtonBox.ButtonRole.AcceptRole)
        self.no_button = buttons.addButton(no_text, QDialogButtonBox.ButtonRole.RejectRole)
        self.yes_button.setAutoDefault(False)
        self.yes_button.setDefault(False)
        self.no_button.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.timed_out = False

    def result_value(self) -> ApprovalResult:
        text = self.feedback.toPlainText().strip()
        if self.timed_out:
            return ApprovalResult("timeout", text)
        accepted = self.result() == QDialog.DialogCode.Accepted
        return ApprovalResult(self._yes if accepted else self._no, text)


class DialogApprover:
    """Show :class:`ExchangeApprovalDialog` on the Qt main thread and await the answer."""

    def __init__(self, parent_getter: Any = None) -> None:
        self._parent_getter = parent_getter or _main_window
        self._open: set[ExchangeApprovalDialog] = set()

    async def ask(self, request: ApprovalRequest, timeout: float) -> ApprovalResult:
        from lightfall.utils.threads import invoke_in_main_thread

        loop = asyncio.get_running_loop()
        future: asyncio.Future[ApprovalResult] = loop.create_future()
        holder: dict[str, ExchangeApprovalDialog] = {}

        def show() -> None:
            dialog = ExchangeApprovalDialog(request, parent=self._parent_getter())
            holder["dialog"] = dialog
            self._open.add(dialog)

            def done(_code: int) -> None:
                self._open.discard(dialog)
                value = dialog.result_value()
                loop.call_soon_threadsafe(
                    lambda: future.done() or future.set_result(value)
                )

            dialog.finished.connect(done)
            dialog.open()
            dialog.raise_()
            dialog.activateWindow()

        invoke_in_main_thread(show, force_event=True)
        try:
            return await asyncio.wait_for(asyncio.shield(future), timeout)
        except asyncio.TimeoutError:
            def expire() -> None:
                dialog = holder.get("dialog")
                if dialog is not None:
                    dialog.timed_out = True
                    dialog.reject()

            invoke_in_main_thread(expire, force_event=True)
            return ApprovalResult("timeout")


def _main_window() -> QWidget | None:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return None
    return app.activeWindow()
