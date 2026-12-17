"""The packaged endstation-7011 agent spec loads and names only tools and skills that exist."""

from pathlib import Path

import pytest

AGENTS = Path(__file__).parents[1] / "src" / "lightfall_endstation_7011" / "agents"


def test_endstation_spec_parses():
    from lightfall.agents.spec import parse_agent_file

    spec = parse_agent_file(AGENTS / "endstation-7011.md", "beamline")
    assert spec.name == "endstation-7011"
    assert "reflection_alignment" in spec.tools
    assert "reflection_alignment" in spec.skills
    assert "sample_exchange" in spec.tools
    assert "sample_exchange" in spec.skills


def test_reflection_plugin_registers_the_spec():
    from lightfall.agents.registry import AgentSpecRegistry

    from lightfall_endstation_7011.alignment import skill

    AgentSpecRegistry.reset_instance()
    skill._AGENTS_REGISTERED = False
    try:
        skill.ReflectionAlignmentAgent()
        assert AgentSpecRegistry.get_instance().get("endstation-7011") is not None
    finally:
        AgentSpecRegistry.reset_instance()
        skill._AGENTS_REGISTERED = False


def test_story_names_the_spec():
    from lightfall.stories.model import load_story

    story = load_story(AGENTS.parent / "stories" / "reflection-alignment.story.yaml")
    assert story.agents.assistant == "endstation-7011"


@pytest.fixture(autouse=True)
def _offscreen(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
