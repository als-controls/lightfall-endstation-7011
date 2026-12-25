import asyncio
import json

from lightfall.agents.tooling import tool

from lightfall_endstation_7011.exchange.interlocks import AxisMove, CommandAction
from lightfall_endstation_7011.exchange.skill import SampleExchangeCommissioningAgent, build_tools


class _Session:
    procedure = "load_from_ll"

    def __init__(self):
        self.calls = []

    async def status(self):
        return {"positions": {"ll_z": 144.6}}

    def procedure_steps(self):
        return [{"id": "precheck"}]

    async def propose(self, step, action, rationale):
        self.calls.append((step, action, rationale))
        return {"decision": "approved"}

    async def propose_sequence(self, items, guard=None, batch=False, supervised=False):
        self.calls.append(("sequence", items))
        self.batch = batch
        self.supervised = supervised
        return {"total": len(items), "completed": len(items), "results": []}

    async def teach(self, step, key, value, note):
        self.calls.append(("teach", key, value))
        return {"key": key, "value": value}

    def remark(self, step, text, source):
        return {"text": text}

    def report(self):
        return {"steps": {}}


def _result(data, is_error=False):
    return {"data": data, "is_error": is_error}


def _error(msg):
    return {"data": msg, "is_error": True}


def _tools(session):
    return {t.name: t for t in build_tools(tool, lambda: session, _result, _error)}


def test_tool_names():
    assert set(_tools(_Session())) == {
        "exchange_preflight", "exchange_status", "exchange_procedure", "exchange_propose_move",
        "exchange_propose_sequence", "exchange_propose_command", "exchange_observe",
        "exchange_teach", "exchange_remark", "exchange_trust_report", "exchange_rotation_sweep",
        "exchange_emergency_stop", "exchange_supervised_start", "exchange_supervised_resume",
        "exchange_supervised_end",
    }


def test_rotation_sweep_tool_passes_its_arguments():
    s = _Session()

    async def rotation_sweep(*args, supervised=False):
        s.calls.append(("sweep", *args))
        s.supervised = supervised
        return {"table": []}

    s.rotation_sweep = rotation_sweep
    out = asyncio.run(_tools(s)["exchange_rotation_sweep"].handler(
        {"step": "check_rotation", "start": -270.2, "stop": -267.7, "target_dy_px": 0.45}))
    assert not out["is_error"]
    assert s.calls == [("sweep", "check_rotation", -270.2, -267.7, 0.5, 1.5, 0.45, "", None)]
    s.calls.clear()
    asyncio.run(_tools(s)["exchange_rotation_sweep"].handler(
        {"step": "check_rotation", "start": -270.2, "stop": -267.7, "finish_at": "crossing"}))
    assert s.calls[0][-1] == "crossing"
    s.calls.clear()
    asyncio.run(_tools(s)["exchange_rotation_sweep"].handler(
        {"step": "check_rotation", "start": -270.2, "stop": -267.7, "finish_at": -268.485}))
    assert s.calls[0][-1] == -268.485


def test_propose_move_and_command_build_actions():
    s = _Session()
    tools = _tools(s)
    asyncio.run(tools["exchange_propose_move"].handler(
        {"step": "align_slot", "axis": "ll_z", "target": 144.4, "rationale": "centre"}))
    asyncio.run(tools["exchange_propose_command"].handler(
        {"step": "grip", "command": "gripper_close", "rationale": "hold"}))
    assert s.calls[0] == ("align_slot", AxisMove("ll_z", 144.4), "centre")
    assert s.calls[1] == ("grip", CommandAction("gripper_close"), "hold")


def test_teach_from_axis_reads_current_position():
    s = _Session()
    out = asyncio.run(_tools(s)["exchange_teach"].handler(
        {"step": "align_slot", "key": "ll_z.slot.2", "from_axis": "ll_z"}))
    assert out["data"]["value"] == 144.6


def test_teach_without_value_is_an_error():
    out = asyncio.run(_tools(_Session())["exchange_teach"].handler({"step": "s", "key": "k"}))
    assert out["is_error"]


def test_plugin_metadata_and_skill_file():
    plugin = SampleExchangeCommissioningAgent()
    assert plugin.name == "sample_exchange"
    skill = (plugin.get_skill_dir() / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\nname: sample-exchange")
    assert json.dumps(plugin.description)


def test_sequence_parses_moves_and_commands_with_default_step():
    s = _Session()
    out = asyncio.run(_tools(s)["exchange_propose_sequence"].handler({
        "step": "approach",
        "actions": [
            {"axis": "grabber_z", "target": 25.0, "rationale": "up"},
            {"axis": "grabber_z", "target": 27.0, "rationale": "up", "step": "approach"},
            {"command": "gripper_close", "rationale": "grab", "step": "grip"},
        ],
    }))
    assert not out["is_error"]
    kind, items = s.calls[0]
    assert kind == "sequence"
    assert [i.step for i in items] == ["approach", "approach", "grip"]
    assert items[0].action == AxisMove("grabber_z", 25.0)
    assert items[2].action == CommandAction("gripper_close")


import pytest  # noqa: E402


@pytest.mark.parametrize("actions", [
    [{"axis": "grabber_z", "target": 1.0, "rationale": "no step anywhere"}],
    [{"axis": "grabber_z", "rationale": "x", "step": "a"}],
    [{"axis": "grabber_z", "target": 1.0, "command": "gate_open", "rationale": "x", "step": "a"}],
    [{"command": "explode", "rationale": "x", "step": "a"}],
    [{"axis": "warp", "target": 1.0, "rationale": "x", "step": "a"}],
])
def test_bad_sequences_are_errors_and_never_reach_the_session(actions):
    s = _Session()
    out = asyncio.run(_tools(s)["exchange_propose_sequence"].handler({"actions": actions}))
    assert out["is_error"] and s.calls == []


def test_procedure_tool_lists_either_procedure():
    tools = _tools(_Session())
    out = asyncio.run(tools["exchange_procedure"].handler({"procedure": "return_to_ll"}))
    assert not out["is_error"]
    data = out["data"]
    assert data["procedure"] == "return_to_ll" and "load_from_ll" in data["available"]
    assert [s["id"] for s in data["steps"]][:2] == ["ret_precheck", "ret_dock_to_hole"]
    bad = asyncio.run(tools["exchange_procedure"].handler({"procedure": "nope"}))
    assert bad["is_error"]


def test_step_ids_resolve_across_procedures_and_are_unique():
    from lightfall_endstation_7011.exchange.procedure import PROCEDURES, get_step

    ids = [s.id for steps in PROCEDURES.values() for s in steps]
    assert len(ids) == len(set(ids))
    assert get_step("load_from_ll", "ret_insert").title == "Push the pin into the hole"
    assert get_step("load_from_ll", "nope") is None


def test_sequence_approval_per_step_is_passed_through():
    s = _Session()
    out = asyncio.run(_tools(s)["exchange_propose_sequence"].handler({
        "step": "clear_dock", "approval": "per_step",
        "actions": [{"axis": "ll_z", "target": 100.0, "rationale": "out"}],
    }))
    assert not out["is_error"] and s.batch is True


def test_sequence_unknown_approval_is_an_error():
    out = asyncio.run(_tools(_Session())["exchange_propose_sequence"].handler({
        "step": "clear_dock", "approval": "none",
        "actions": [{"axis": "ll_z", "target": 100.0, "rationale": "out"}],
    }))
    assert out["is_error"]


def test_emergency_stop_tool_trips_but_cannot_reset():
    from lightfall_endstation_7011.exchange.estop import EmergencyStop

    s = _Session()
    s.estop = EmergencyStop()
    stopped = []
    s.estop.register_stopper("axes", lambda: stopped.append(1))
    out = asyncio.run(_tools(s)["exchange_emergency_stop"].handler({"reason": "dock lifted"}))
    assert s.estop.tripped and stopped == [1]
    assert s.estop.state().source == "agent" and "dock lifted" in str(out)
    assert not any("reset" in name for name in _tools(s))


def test_sequence_approval_supervised_is_passed_through():
    s = _Session()
    out = asyncio.run(_tools(s)["exchange_propose_sequence"].handler({
        "step": "clear_dock", "approval": "supervised",
        "actions": [{"axis": "ll_z", "target": 100.0, "rationale": "out"}],
    }))
    assert not out["is_error"] and s.supervised is True and s.batch is False


def test_rotation_sweep_tool_passes_supervised():
    s = _Session()

    async def rotation_sweep(*args, supervised=False):
        s.supervised = supervised
        return {"table": []}

    s.rotation_sweep = rotation_sweep
    out = asyncio.run(_tools(s)["exchange_rotation_sweep"].handler(
        {"step": "check_rotation", "start": -270.2, "stop": -267.7, "approval": "supervised"}))
    assert not out["is_error"] and s.supervised is True
    out = asyncio.run(_tools(s)["exchange_rotation_sweep"].handler(
        {"step": "check_rotation", "start": -270.2, "stop": -267.7, "approval": "nope"}))
    assert out["is_error"]
