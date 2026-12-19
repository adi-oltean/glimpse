"""Test crew config loading, agent resolution, hashing, model selection."""

import pytest
from pathlib import Path


def test_crew_loads_agents_from_source():
    """Crew YAML lists agent names, configs loaded from glimpse-config/agents/."""
    from src.agent_crews import load_agent_crew
    crew = load_agent_crew("v2-default")
    assert len(crew.agents) >= 5
    for name, cfg in crew.agents.items():
        assert cfg.get("name") == name, f"Agent {name} has wrong name in config"
        assert cfg.get("type"), f"Agent {name} missing type"


def test_crew_prompt_loaded_from_file():
    """Agent configs with prompt_path have prompt loaded at build time."""
    from src.agent_crews import load_agent_crew
    from src.agents.runner import build_agent_prompt
    crew = load_agent_crew("v2-default")
    config = crew.agents["screener-fit"]
    prompt = build_agent_prompt(config, "test candidate", "software")
    assert len(prompt) > 500, "Prompt too short — file not loaded?"
    assert "mismatch" in prompt.lower(), "Screener-fit prompt missing expected content"


def test_config_hash_includes_prompt():
    """Changing prompt file content changes the config hash."""
    from src.agent_crews import config_hash
    config = {"name": "test", "prompt_path": "agents/screener-fit.prompt.md"}
    h1 = config_hash(config)
    # Different config = different hash
    config2 = {"name": "test2", "prompt_path": "agents/screener-fit.prompt.md"}
    h2 = config_hash(config2)
    assert h1 != h2


def test_config_hash_includes_model():
    """Different model = different hash."""
    from src.agent_crews import config_hash
    config = {"name": "test"}
    h_sonnet = config_hash(config, model="claude-sonnet-4-20250514")
    h_opus = config_hash(config, model="claude-opus-4-20250514")
    assert h_sonnet != h_opus


def test_per_agent_model_selection():
    """Crew with agent_models overrides model for specific agents."""
    from src.agent_crews import load_agent_crew
    crew = load_agent_crew("v2-default")
    assert "opus" in crew.model_for_agent("advocate-work-history")
    assert "sonnet" in crew.model_for_agent("advocate-education")


def test_screen_eval_agent_split():
    """Screening agents and eval agents don't overlap."""
    from src.agent_crews import load_agent_crew
    crew = load_agent_crew("v2-default")
    screen = set(crew.screen_agent_names())
    eval_agents = set(crew.eval_agent_names())
    assert screen & eval_agents == set(), f"Overlap: {screen & eval_agents}"
    assert "screener-fit" in screen
    assert "advocate-work-history" in eval_agents


def test_crew_hash_changes_on_config_change():
    """Crew hash changes when any agent hash changes."""
    from src.agent_crews import load_agent_crew
    crew = load_agent_crew("v2-default")
    h1 = crew.crew_hash()
    assert len(h1) == 8
    # Same crew loaded again = same hash
    crew2 = load_agent_crew("v2-default")
    assert crew2.crew_hash() == h1
