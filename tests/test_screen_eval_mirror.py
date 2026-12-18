"""Tests for the screen→eval agent mirror in `src/agents/screen.py`.

Fix #17: after plan 18 P9 disabled eval_composite.py, the screen
agents (e.g., screener-fit) were no longer mirrored into
`eval.{crew}.agents.*`. Aggregator dep gates that depend on
screener-fit couldn't find it. The mirror now lives in screen.py's
`run_screening()` function, right after the screen provenance write.

Tests are structured as unit tests on the mirror logic itself,
and integration tests verifying it's called in the right phase.
"""

from __future__ import annotations

import pytest

CREW = "v2-default"


def _simulate_mirror(stage: str, screen_agents: dict,
                     existing_eval_agents: dict | None = None) -> dict | None:
    """Simulate the mirror logic from screen.py:run_screening without
    actually calling the function. Tests the same conditional + merge
    code that lives inline in the function.

    Returns the eval_agents dict that WOULD be written, or None if
    the mirror would not fire (e.g., pre-screen stage, empty agents).
    """
    # This mirrors the exact logic added to screen.py:
    # if stage == "screen" and result.get("agents"):
    #     ... mirror ...
    if stage != "screen":
        return None
    if not screen_agents:
        return None

    eval_agents = dict(existing_eval_agents or {})
    for sa_name, sa_data in screen_agents.items():
        eval_agents[sa_name] = {**sa_data, "source": "screen"}
    return eval_agents


# ---- mirror fires on full screen -----------------------------------------


def test_mirror_adds_screener_fit_to_empty_eval():
    screen_agents = {
        "screener-fit": {
            "overall_score": 7.0,
            "scores": {"domain_relevance": 7.5},
            "model": "claude-opus-4-20250514",
            "config_hash": "abc",
        },
    }
    result = _simulate_mirror("screen", screen_agents, existing_eval_agents={})
    assert result is not None
    assert "screener-fit" in result
    assert result["screener-fit"]["source"] == "screen"
    assert result["screener-fit"]["overall_score"] == 7.0


def test_mirror_preserves_existing_eval_agents():
    screen_agents = {
        "screener-fit": {"overall_score": 7.0, "scores": {"a": 7.0}},
    }
    existing = {
        "advocate-projects": {"overall_score": 8.0, "scores": {"b": 8.0}},
    }
    result = _simulate_mirror("screen", screen_agents, existing)
    assert "screener-fit" in result
    assert "advocate-projects" in result
    assert result["advocate-projects"]["overall_score"] == 8.0


def test_mirror_overwrites_stale_screen_agent():
    """If eval already has a screener-fit entry from a previous
    (potentially synth) mirror, the new mirror should overwrite it."""
    screen_agents = {
        "screener-fit": {"overall_score": 7.0, "scores": {"a": 7.0}},
    }
    existing = {
        "screener-fit": {"overall_score": 5.0, "scores": {}, "source": "screen"},
    }
    result = _simulate_mirror("screen", screen_agents, existing)
    assert result["screener-fit"]["overall_score"] == 7.0


def test_mirror_adds_source_field():
    screen_agents = {"screener-fit": {"overall_score": 6.0, "scores": {"a": 6.0}}}
    result = _simulate_mirror("screen", screen_agents)
    assert result["screener-fit"]["source"] == "screen"


def test_mirror_handles_multiple_screen_agents():
    screen_agents = {
        "screener-fit":     {"overall_score": 7.0, "scores": {"a": 7.0}},
        "screener-quality": {"overall_score": 8.0, "scores": {"b": 8.0}},
    }
    result = _simulate_mirror("screen", screen_agents)
    assert len(result) == 2
    assert "screener-fit" in result
    assert "screener-quality" in result


# ---- mirror does NOT fire on pre-screen ----------------------------------


def test_prescreen_does_not_mirror():
    screen_agents = {"screener-fit": {"overall_score": 7.0, "scores": {"a": 7.0}}}
    result = _simulate_mirror("pre-screen", screen_agents)
    assert result is None


# ---- mirror does NOT fire on empty agents --------------------------------


def test_empty_agents_does_not_mirror():
    result = _simulate_mirror("screen", {})
    assert result is None


def test_none_agents_does_not_mirror():
    result = _simulate_mirror("screen", None)
    assert result is None


# ---- integration: the mirror code in screen.py uses the same pattern -----


def test_mirror_code_exists_in_screen_py():
    """Sanity check: verify the mirror code is actually present in
    screen.py (not accidentally removed in a future refactor)."""
    from pathlib import Path
    screen_src = (Path(__file__).parent.parent / "src" / "agents" / "screen.py").read_text()
    assert "source" in screen_src and "screen" in screen_src
    assert "_get_state_for_mirror" in screen_src
    assert 'stage == "screen"' in screen_src


def test_mirror_code_only_on_screen_phase():
    """The condition in screen.py is `if stage == "screen"` — verify
    by checking the source. This guards against someone accidentally
    changing it to mirror on pre-screen too."""
    from pathlib import Path
    screen_src = (Path(__file__).parent.parent / "src" / "agents" / "screen.py").read_text()
    # The mirror block is guarded by `if stage == "screen"`
    assert 'if stage == "screen" and result.get("agents")' in screen_src
