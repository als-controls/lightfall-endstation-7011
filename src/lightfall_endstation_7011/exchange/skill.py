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

from lightfall_endstation_7011.exchange.commissioning import SequenceItem
from lightfall_endstation_7011.exchange.config import (
    LL_ROT_MIN_OVERTRAVEL_DEG,
    ExchangeConfig,
    manual_commands_from_env,
)
from lightfall_endstation_7011.exchange.interlocks import AxisMove, CommandAction
from lightfall_endstation_7011.exchange.journal import Journal
from lightfall_endstation_7011.exchange.procedure import PROCEDURES
from lightfall_endstation_7011.exchange.vision_service import GuardSpec, QueueGuard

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

    from lightfall_endstation_7011.exchange.vision.bcs_camera import BcsVideoClient
    from lightfall_endstation_7011.exchange.vision_service import VisionService

    config = ExchangeConfig(manual_commands=manual_commands_from_env())
    io = CatalogIO(config, DeviceCatalog.get_instance, call_main=run_on_main_thread)
    vision = VisionService(BcsVideoClient(), journal_path().parent / "vision",
                           clearance_mm=config.limits.grabber_clearance_mm)
    return CommissioningSession(io, DialogApprover(), Journal(journal_path()), config,
                                vision=vision)


def build_tools(tool, get_session, result, error) -> list[Any]:
    """Create the tool specs. Split out so tests can drive them with a fake session."""

    @tool(
        name="exchange_status",
        description=(
            "Read-only snapshot of the sample exchanger: positions of ll_z, ll_rot, "
            "grabber_rot, grabber_z, theta; whether each is moving; motor soft limits; EPS "
            "flags (gripper COMMANDED state, VVR1104 open/closed, grabber parked switch, LL "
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
            "An exchange procedure as steps (load_from_ll, or return_to_ll to put a peg "
            "back into the dock): id, purpose, actions, what the cameras should show "
            "(expect), and what automating the step would take. Steps with enabled=false "
            "(the chamber leg) must not be attempted yet. Proposals may use step ids from "
            "either procedure."
        ),
        input_schema={"type": "object", "properties": {
            "procedure": {"type": "string", "enum": list(PROCEDURES),
                          "description": "default: load_from_ll"}}},
    )
    async def exchange_procedure(args: dict) -> dict[str, Any]:
        name = args.get("procedure") or get_session().procedure
        if name not in PROCEDURES:
            return error(f"unknown procedure {name!r}; known: {sorted(PROCEDURES)}")
        return result({"procedure": name, "available": sorted(PROCEDURES),
                       "steps": [s.as_dict() for s in PROCEDURES[name]]})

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
        name="exchange_propose_sequence",
        description=(
            "Queue several actions (moves and/or EPS commands) that run one after another, "
            "each through the same flow as exchange_propose_move: interlocks on fresh "
            "readings, an approval dialog, execution, readback and the operator's "
            "as-expected verdict. Returns only when every action has completed cleanly or "
            "the queue stops at the first one that is refused, rejected, times out, fails, "
            "misses its target or is marked not as expected, or when the optional camera "
            "`guard` trips (deflection limits, grabber mismatch, or a stop_when condition "
            "such as seated/released reached). Read the per-action results before proposing "
            "more. At most 20 actions. approval=\"per_step\": ONE approval dialog for the "
            "whole queue and ONE verdict at the end, only for motor moves in steps the "
            "operator promoted (every LL step since 2026-12-18; never EPS commands); "
            "interlocks, readback, camera and guard still run on every move. "
            "approval=\"supervised\": inside an active supervised run "
            "(exchange_supervised_start), no dialogs; motor moves only; a default camera "
            "guard applies when none is given. A missed readback, a deflection step trip or "
            "a moved camera trips the emergency stop; anything else that stops the queue "
            "pauses the run (the operator approves a resume); seating in `approach` always "
            "pauses for the grip."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "step": {"type": "string",
                         "description": "default procedure step id for every action"},
                "approval": {
                    "type": "string", "enum": ["per_action", "per_step", "supervised"],
                    "description": ("default per_action; per_step = one approval and one "
                                    "verdict for the queue (promoted steps only); "
                                    "supervised = no dialogs, inside an active "
                                    "supervised run"),
                },
                "actions": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {
                            "step": {"type": "string",
                                     "description": "overrides the default step"},
                            "axis": {"type": "string", "enum": list(AXIS_KEYS)},
                            "target": {"type": "number"},
                            "command": {"type": "string", "enum": list(COMMAND_KEYS)},
                            "rationale": {"type": "string"},
                        },
                        "required": ["rationale"],
                    },
                },
                "guard": {
                    "type": "object",
                    "description": (
                        "Optional camera guard, checked on the observation after each "
                        "action; the queue stops when it trips. Needs a dock baseline for "
                        "the current pose for the deflection limits."
                    ),
                    "properties": {
                        "max_deflection_mm": {"type": ["number", "null"],
                                              "description": "default 0.35"},
                        "max_deflection_step_mm": {
                            "type": ["number", "null"],
                            "description": ("default 0.08; how far the dock may move AWAY "
                                            "from its baseline in one step (relaxing back "
                                            "toward it does not count)")},
                        "max_grabber_error_mm": {"type": ["number", "null"],
                                                 "description": "default 0.4"},
                        "stop_when": {"type": "array", "items": {
                            "type": "string",
                            "enum": ["seated", "released", "gripper_open",
                                     "gripper_closed", "dock_clear"]}},
                        "require_camera": {"type": "boolean", "description": "default true"},
                    },
                },
            },
            "required": ["actions"],
        },
    )
    async def exchange_propose_sequence(args: dict) -> dict[str, Any]:
        try:
            items = parse_sequence(args)
            session = get_session()
            guard = make_guard(session, args)
        except (KeyError, TypeError, ValueError) as exc:
            return error(f"bad sequence: {exc}")
        try:
            approval = str(args.get("approval") or "per_action")
            if approval not in ("per_action", "per_step", "supervised"):
                return error(f"bad sequence: unknown approval {approval!r}")
            return result(await session.propose_sequence(
                items, guard=guard, batch=(approval == "per_step"),
                supervised=(approval == "supervised")))
        except ValueError as exc:
            return error(f"bad sequence: {exc}")
        except Exception as exc:  # noqa: BLE001
            return error(f"sequence failed: {exc}")

    @tool(
        name="exchange_rotation_sweep",
        description=(
            "Parked ll_rot calibration sweep for the rotation check (steps check_rotation, "
            "ret_check_rotation) with ONE approval and ONE verdict. First an overtravel move "
            "to start - overtravel_deg (in the sweep direction), then every point from start "
            "to stop in step_deg steps, so all points are approached from the same side (the "
            "dock edge reading depends on the direction ll_rot last moved). Each move is "
            "interlock-checked on fresh readings, needs the grabber parked, is read back and "
            "observed once the image has settled (judged from the frames). Returns the "
            "table (readback, settled edge, dy_px vs the rotation reference nearest this "
            "LL Z), the readbacks where dy crosses target_dy_px, and the closest point. "
            "finish_at (a readback, or \"crossing\") then goes there under the same "
            "approval, approached from the sweep's side with an overtravel of at least "
            "1.5 deg (the ll_rot backlash is ~1.2 deg), and reports the reading there "
            "(finish). Without it the sweep ends at the last point. At most 20 moves. "
            "approval=\"supervised\": inside an active supervised run, no dialogs; a "
            "missed readback or a moved camera trips the emergency stop, other problems "
            "pause the run, and so does a finish angle the sweep does not confirm (crossing "
            "more than 1 deg away, or none)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "step": {"type": "string", "enum": ["check_rotation", "ret_check_rotation"]},
                "start": {"type": "number", "description": "first sweep point (ll_rot readback)"},
                "stop": {"type": "number", "description": "last sweep point"},
                "step_deg": {"type": "number", "description": "default 0.5"},
                "overtravel_deg": {"type": "number",
                                   "description": ("default 1.5 (more than the ~1.2 deg "
                                                   "ll_rot backlash)")},
                "target_dy_px": {"type": "number",
                                 "description": ("dy to look for; default 0 (about +0.45 "
                                                 "with a peg in the hole, 2026-12-17)")},
                "rationale": {"type": "string"},
                "finish_at": {
                    "type": ["number", "string"],
                    "description": ("optional: a readback, or \"crossing\" (the single "
                                    "crossing of target_dy_px) to end the sweep at, "
                                    "approached from the sweep's side"),
                },
                "approval": {"type": "string", "enum": ["sweep", "supervised"],
                             "description": "default sweep (one approval, one verdict)"},
            },
            "required": ["step", "start", "stop"],
        },
    )
    async def exchange_rotation_sweep(args: dict) -> dict[str, Any]:
        try:
            approval = str(args.get("approval") or "sweep")
            if approval not in ("sweep", "supervised"):
                return error(f"bad sweep: unknown approval {approval!r}")
            return result(await get_session().rotation_sweep(
                str(args["step"]), float(args["start"]), float(args["stop"]),
                float(args.get("step_deg", 0.5)),
                float(args.get("overtravel_deg", LL_ROT_MIN_OVERTRAVEL_DEG)),
                float(args.get("target_dy_px", 0.0)), str(args.get("rationale", "")),
                _finish_arg(args.get("finish_at")), supervised=(approval == "supervised")))
        except ValueError as exc:
            return error(f"bad sweep: {exc}")
        except Exception as exc:  # noqa: BLE001
            return error(f"sweep failed: {exc}")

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
        name="exchange_observe",
        description=(
            "Grab a Load Lock Cam frame and measure: dock underside and deflection (against "
            "the parked baseline for this LL Z / LL rot), whether the dock is over the "
            "grabber axis, gripper open/closed from the prong position, grabber height from "
            "the image, flange rim (seating), pin out / released, and alignment offsets "
            "against taught hole templates. Frame and result are saved to the dataset. "
            "set_baseline: teach the dock rest position (grabber must be parked). "
            "teach_template: save the dock profile as the alignment template for a hole "
            "(e.g. 'face_a.hole1'), best while that hole's pin is engaged on the grabber. "
            "teach_rotation_ref: save the dock edge height as the rotation reference for a "
            "face and hole (e.g. 'face_a.hole2'), grabber parked, at an ll_rot the grabber "
            "is known to pass that hole's flange at, approached with the backlash taken up "
            "(overtravel first); put what was in the hole in `note`. The edge is not "
            "parallel to the LL Z travel, so each hole needs its own reference. With a "
            "reference within 1 mm of the current LL Z, observations made with the grabber "
            "parked include `rotation` (edge dy_px vs that reference, est_offset_deg, "
            "suggest_ll_rot; provisional calibration); farther away the reading is flagged "
            "ref_ll_z_mismatch and gives no estimate. teach_zoom_ref: after the camera was "
            "moved (knocked, re-aimed), make this frame's notch period (corrected for the "
            "dock angle) the zoom reference the camera-moved check compares with; grabber "
            "parked, dock over the axis near face A's pass angle; say why in `note`. "
            "No hardware moves."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "label": {"type": "string", "description": "short tag for the saved frame"},
                "set_baseline": {"type": "boolean"},
                "teach_template": {"type": "string"},
                "teach_rotation_ref": {"type": "string"},
                "teach_zoom_ref": {"type": "boolean"},
                "note": {"type": "string",
                         "description": "with teach_rotation_ref: conditions (hole load, "
                                        "approach); with teach_zoom_ref: why"},
            },
        },
    )
    async def exchange_observe(args: dict) -> dict[str, Any]:
        try:
            return result(await get_session().observe(
                str(args.get("label") or "observe"), bool(args.get("set_baseline")),
                args.get("teach_template") or None,
                args.get("teach_rotation_ref") or None, str(args.get("note") or ""),
                bool(args.get("teach_zoom_ref"))))
        except Exception as exc:  # noqa: BLE001
            return error(f"observe failed: {exc}")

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

    @tool(
        name="exchange_emergency_stop",
        description=(
            "EMERGENCY STOP: stop every exchanger axis now and latch. While latched every "
            "exchange action is refused and a running queue or sweep ends at its next "
            "action. Use it the moment the camera or the operator reports something going "
            "wrong during motion. You cannot reset it: only the operator can, with Reset on "
            "the Sample Transfer panel. Then re-check the state (exchange_status) before "
            "proposing anything."
        ),
        input_schema={
            "type": "object",
            "properties": {"reason": {"type": "string", "description": "what you saw"}},
            "required": ["reason"],
        },
    )
    async def exchange_emergency_stop(args: dict) -> dict[str, Any]:
        from lightfall_endstation_7011.exchange.estop import ESTOP  # noqa: PLC0415

        estop = ESTOP
        try:  # creating the session registers its axes with the stop
            estop = getattr(get_session(), "estop", None) or ESTOP
        except Exception:  # noqa: BLE001 - stop regardless
            pass
        return result(estop.trip(str(args.get("reason", "")), source="agent"))

    @tool(
        name="exchange_supervised_start",
        description=(
            "Ask the operator ONCE to approve a supervised run for a task (e.g. \"hole 4 -> "
            "hole 1\"). While it is active, exchange_propose_sequence and "
            "exchange_rotation_sweep with approval=\"supervised\" run without dialogs in "
            "the LL steps; every move is still interlocked, read back, observed and guarded. "
            "Refused while the emergency stop is latched, before the pre-run check passes, "
            "or without the Load Lock Cam. Time-limited (max_minutes, default and cap 120)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "what the run will do"},
                "max_minutes": {"type": "number"},
            },
            "required": ["task"],
        },
    )
    async def exchange_supervised_start(args: dict) -> dict[str, Any]:
        try:
            return result(await get_session().start_supervised(
                str(args["task"]), args.get("max_minutes")))
        except ValueError as exc:
            return error(f"cannot start: {exc}")

    @tool(
        name="exchange_supervised_resume",
        description=(
            "Ask the operator to resume a PAUSED supervised run (after the grip, or after "
            "any pause; say in `note` what was checked or corrected). Refused while the "
            "emergency stop is latched: the operator resets it on the panel first."
        ),
        input_schema={
            "type": "object",
            "properties": {"note": {"type": "string"}},
        },
    )
    async def exchange_supervised_resume(args: dict) -> dict[str, Any]:
        try:
            return result(await get_session().resume_supervised(str(args.get("note", ""))))
        except ValueError as exc:
            return error(f"cannot resume: {exc}")

    @tool(
        name="exchange_supervised_end",
        description=(
            "End the supervised run with ONE operator verdict for the whole run (applied to "
            "every move in it in the trust report). Give a short `summary` of what ran, "
            "pauses and corrections."
        ),
        input_schema={
            "type": "object",
            "properties": {"summary": {"type": "string"}},
        },
    )
    async def exchange_supervised_end(args: dict) -> dict[str, Any]:
        try:
            return result(await get_session().end_supervised(str(args.get("summary", ""))))
        except ValueError as exc:
            return error(f"cannot end: {exc}")

    return [exchange_preflight, exchange_status, exchange_procedure, exchange_propose_move,
            exchange_propose_sequence, exchange_rotation_sweep, exchange_propose_command,
            exchange_observe,
            exchange_teach, exchange_remark, exchange_trust_report, exchange_emergency_stop,
            exchange_supervised_start, exchange_supervised_resume, exchange_supervised_end]


AXIS_KEYS = ("ll_z", "ll_rot", "grabber_rot", "grabber_z", "theta")
COMMAND_KEYS = ("gripper_open", "gripper_close", "gate_open", "gate_close")


def _finish_arg(raw: Any) -> float | str | None:
    """finish_at: absent/null, "crossing", or a readback (number or numeric string)."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        if raw.strip().lower() == "crossing":
            return "crossing"
        return float(raw)
    return float(raw)


def parse_sequence(args: dict) -> list[SequenceItem]:
    """Turn the tool's ``actions`` list into queue items; reject anything ambiguous."""
    default_step = args.get("step")
    items = []
    for i, raw in enumerate(args["actions"], 1):
        step = raw.get("step") or default_step
        if not step:
            raise ValueError(f"action {i}: no step (give `step` on the action or the call)")
        has_move = "axis" in raw or "target" in raw
        if has_move == ("command" in raw):
            raise ValueError(f"action {i}: give either axis+target or command")
        if has_move:
            if raw.get("axis") not in AXIS_KEYS or raw.get("target") is None:
                raise ValueError(f"action {i}: needs a known axis and a target")
            action = AxisMove(str(raw["axis"]), float(raw["target"]))
        else:
            if raw["command"] not in COMMAND_KEYS:
                raise ValueError(f"action {i}: unknown command {raw['command']!r}")
            action = CommandAction(str(raw["command"]))
        items.append(SequenceItem(str(step), action, str(raw.get("rationale", ""))))
    return items


def make_guard(session, args: dict):
    """Camera guard for a queue from the tool's ``guard`` argument (None: no guard)."""
    raw = args.get("guard")
    if raw is None:
        return None
    if getattr(session, "vision", None) is None:
        raise ValueError("a camera guard needs the Load Lock Cam, which this session lacks")
    return QueueGuard(GuardSpec.from_args(raw))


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
