"""SampleExchangeCommissioningAgent: walk the exchange procedure, one approved move at a time.

The agent proposes; the interlocks filter; Sophie approves each action in a modal
dialog and then confirms whether it went as expected. Read-only tools are free; every
tool that moves hardware or saves a taught value asks through the dialog itself, so
the session's own permission mode ("always allow", bypass) cannot skip it.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from lightfall.plugins.tool_plugin import ToolPlugin
from lightfall.utils.logging import logger

from lightfall_endstation_7011.exchange.config import ExchangeConfig
from lightfall_endstation_7011.exchange.interlocks import AxisMove, CommandAction
from lightfall_endstation_7011.exchange.journal import Journal

JOURNAL_ENV = "LIGHTFALL_EXCHANGE_DIR"


def journal_path() -> Path:
    base = os.environ.get(JOURNAL_ENV)
    root = Path(base) if base else Path.home() / ".lightfall" / "exchange"
    return root / "commissioning.jsonl"


def _default_session():
    from lightfall.claude._internal.threading import run_on_main_thread
    from lightfall.devices import DeviceCatalog

    from lightfall_endstation_7011.exchange.approval_dialog import DialogApprover
    from lightfall_endstation_7011.exchange.commissioning import CommissioningSession
    from lightfall_endstation_7011.exchange.hardware import CatalogIO

    config = ExchangeConfig()
    io = CatalogIO(config, DeviceCatalog.get_instance, call_main=run_on_main_thread)
    return CommissioningSession(io, DialogApprover(), Journal(journal_path()), config)


def build_tools(tool, get_session, result, error) -> list[Any]:
    """Create the tool specs. Split out so tests can drive them with a fake session."""

    @tool(
        name="exchange_status",
        description=(
            "Read-only snapshot of the sample exchanger: positions of ll_z, ll_rot, "
            "grabber_rot, grabber_z, theta; whether each is moving; motor soft limits; EPS "
            "flags (gripper COMMANDED state, VVR1104 open/closed, transfer arm retracted, LL "
            "vacuum OK); and values taught so far. Call before proposing any action."
        ),
        input_schema={"type": "object", "properties": {}},
    )
    async def exchange_status(args: dict) -> dict[str, Any]:
        try:
            return result(await get_session().status())
        except Exception as exc:  # noqa: BLE001
            return error(f"status failed: {exc}")

    @tool(
        name="exchange_preflight",
        description=(
            "Pre-run check, read-only, REQUIRED once per session before any proposal: every "
            "axis found in the device catalog with readable position and soft limits, write "
            "access where reported, EPS flags readable (incl. the VVR1104 PV spelling). "
            "Returns passed, blockers (must be fixed; proposals are refused until then) and "
            "warnings (tell the operator)."
        ),
        input_schema={"type": "object", "properties": {}},
    )
    async def exchange_preflight(args: dict) -> dict[str, Any]:
        try:
            return result(await get_session().preflight())
        except Exception as exc:  # noqa: BLE001
            return error(f"preflight failed: {exc}")

    @tool(
        name="exchange_procedure",
        description=(
            "The load-from-LL procedure as steps: id, purpose, actions, what the cameras "
            "should show (expect), and what automating the step would take. Steps with "
            "enabled=false (the chamber leg) must not be attempted yet."
        ),
        input_schema={"type": "object", "properties": {}},
    )
    async def exchange_procedure(args: dict) -> dict[str, Any]:
        return result({"procedure": get_session().procedure,
                       "steps": get_session().procedure_steps()})

    @tool(
        name="exchange_propose_move",
        description=(
            "Propose ONE motor move. It is checked against the interlocks; if allowed, the "
            "operator approves or rejects it in a dialog; if approved it runs, reads back, "
            "and the operator says whether it went as expected. Returns the decision, any "
            "interlock violations, readback, the operator's verdict and feedback. Never "
            "chain moves without reading this result."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "step": {"type": "string", "description": "procedure step id"},
                "axis": {"type": "string",
                         "enum": ["ll_z", "ll_rot", "grabber_rot", "grabber_z", "theta"]},
                "target": {"type": "number", "description": "absolute target in axis units"},
                "rationale": {"type": "string",
                              "description": "one sentence: why this move, now"},
            },
            "required": ["step", "axis", "target", "rationale"],
        },
    )
    async def exchange_propose_move(args: dict) -> dict[str, Any]:
        try:
            action = AxisMove(str(args["axis"]), float(args["target"]))
            return result(await get_session().propose(
                str(args["step"]), action, str(args.get("rationale", ""))))
        except Exception as exc:  # noqa: BLE001
            return error(f"proposal failed: {exc}")

    @tool(
        name="exchange_propose_command",
        description=(
            "Propose ONE EPS command: gripper_open, gripper_close, gate_open, gate_close. "
            "Same approve / execute / confirm flow as exchange_propose_move. The gripper has "
            "no state sensor: ask the operator (and later the camera) whether it changed."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "step": {"type": "string"},
                "command": {"type": "string",
                            "enum": ["gripper_open", "gripper_close", "gate_open", "gate_close"]},
                "rationale": {"type": "string"},
            },
            "required": ["step", "command", "rationale"],
        },
    )
    async def exchange_propose_command(args: dict) -> dict[str, Any]:
        try:
            action = CommandAction(str(args["command"]))
            return result(await get_session().propose(
                str(args["step"]), action, str(args.get("rationale", ""))))
        except Exception as exc:  # noqa: BLE001
            return error(f"proposal failed: {exc}")

    @tool(
        name="exchange_teach",
        description=(
            "Save a value the automated procedure will need (e.g. ll_rot.slot_view.face_a, "
            "ll_rot.exchange.face_a, ll_z.clear, grabber_rot.working). Pass `value`, or "
            "`from_axis` to save an axis's current position. The operator confirms in a "
            "dialog."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "step": {"type": "string"},
                "key": {"type": "string"},
                "value": {"type": "number"},
                "from_axis": {"type": "string",
                              "enum": ["ll_z", "ll_rot", "grabber_rot", "grabber_z", "theta"]},
                "note": {"type": "string"},
            },
            "required": ["step", "key"],
        },
    )
    async def exchange_teach(args: dict) -> dict[str, Any]:
        try:
            session = get_session()
            value = args.get("value")
            if args.get("from_axis"):
                value = (await session.status())["positions"].get(args["from_axis"])
            if value is None:
                return error("give `value` or a readable `from_axis`")
            return result(await session.teach(
                str(args["step"]), str(args["key"]), value, str(args.get("note", ""))))
        except Exception as exc:  # noqa: BLE001
            return error(f"teach failed: {exc}")

    @tool(
        name="exchange_remark",
        description=(
            "Record the operator's feedback or an observation against a step (what they saw, "
            "what should change in the procedure). Use for anything said in chat that the "
            "dialogs did not capture. No hardware effect."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "step": {"type": "string"},
                "text": {"type": "string"},
                "source": {"type": "string", "enum": ["operator", "agent"]},
            },
            "required": ["step", "text"],
        },
    )
    async def exchange_remark(args: dict) -> dict[str, Any]:
        return result(get_session().remark(
            str(args["step"]), str(args["text"]), str(args.get("source", "operator"))))

    @tool(
        name="exchange_trust_report",
        description=(
            "Per-step evidence from the commissioning journal: proposals, interlock refusals, "
            "rejections, executed moves, operator-confirmed outcomes, the current streak of "
            "clean runs, feedback, and whether the step is a candidate for more automation."
        ),
        input_schema={"type": "object", "properties": {}},
    )
    async def exchange_trust_report(args: dict) -> dict[str, Any]:
        return result(get_session().report())

    return [exchange_preflight, exchange_status, exchange_procedure, exchange_propose_move,
            exchange_propose_command, exchange_teach, exchange_remark, exchange_trust_report]


class SampleExchangeCommissioningAgent(ToolPlugin):
    """Commission the load-lock sample exchange with per-move operator approval."""

    def __init__(self) -> None:
        super().__init__()
        self._session = None

    def _get_session(self):
        if self._session is None:
            self._session = _default_session()
        return self._session

    def get_skill_dir(self) -> Path:
        return Path(__file__).parent.parent / "skills" / "sample_exchange"

    @property
    def name(self) -> str:
        return "sample_exchange"

    @property
    def display_name(self) -> str:
        return "Sample Exchange Commissioning"

    @property
    def description(self) -> str:
        return "Step through the load-lock sample exchange with per-move operator approval"

    @property
    def category(self) -> str:
        return "operations"

    @property
    def priority(self) -> int:
        return 40

    def create_tools(self) -> list[Any]:
        try:
            from lightfall.agents.tooling import tool
        except ImportError:
            logger.warning("lightfall.agents.tooling unavailable; sample_exchange tools disabled")
            return []
        from lightfall.plugins.agents._mcp_helpers import mcp_error, mcp_result

        return build_tools(tool, self._get_session, mcp_result, mcp_error)
