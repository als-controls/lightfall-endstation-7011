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
        "exchange_propose_command", "exchange_teach", "exchange_remark",
        "exchange_trust_report",
    }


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
