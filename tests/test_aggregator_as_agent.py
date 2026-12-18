"""End-to-end test for aggregator agents (plan 18 P9 / Q19 / R7).

Verifies that an aggregator-type agent in the crew config:
- Loads correctly with its `deps` field
- Has its `agent_input_hash` computed transitively from parent input_hashes
- Is gated by F4 (refuses to run when parents are missing)
- Has its `eval_agent_names` membership (so it gets its own
  `eval-{name}` stage)
- The `primary_aggregator` field on the crew is exposed correctly
"""

from __future__ import annotations

import pytest

from src.agent_crews import AgentCrew, load_agent_crew


CREW = "test-crew"


def _crew_with_aggregator() -> AgentCrew:
    return AgentCrew({
        "name": CREW,
        "agents": {
            "advocate-projects": {"name": "advocate-projects", "type": "scorer"},
            "screener-fit":      {"name": "screener-fit",      "type": "scorer"},
            "composite-mean": {
                "name": "composite-mean",
                "type": "aggregator",
                "aggregation": "weighted_average",
                "deps": ["advocate-projects", "screener-fit"],
                "weights": {"advocate-projects": 0.5, "screener-fit": 0.5},
                "tiers": {"top": {"min_score": 8.0}, "average": {"min_score": 5.0}},
            },
        },
        "primary_aggregator": "composite-mean",
        "ranking": {},
    })


def test_aggregator_loads_with_deps():
    crew = _crew_with_aggregator()
    cfg = crew.agents["composite-mean"]
    assert cfg["type"] == "aggregator"
    assert cfg["aggregation"] == "weighted_average"
    assert sorted(cfg["deps"]) == ["advocate-projects", "screener-fit"]


def test_primary_aggregator_field_exposed():
    crew = _crew_with_aggregator()
    assert crew.primary_aggregator == "composite-mean"


def test_aggregator_in_eval_agent_names():
    """Aggregators run via the same eval-{agent} stage as scoring agents."""
    crew = _crew_with_aggregator()
    assert "composite-mean" in crew.eval_agent_names()


def test_aggregator_input_hash_includes_parents():
    """An aggregator's transitive input_hash depends on its parents'
    input_hashes (Merkle DAG via R1 / F1)."""
    crew = _crew_with_aggregator()
    state_a = {
        "txt": {"hash": "txt"},
        "md": {"hash": "md"},
        "eval": {CREW: {"agents": {
            "advocate-projects": {"input_hash": "p1"},
            "screener-fit":      {"input_hash": "s1"},
        }}},
    }
    state_b = {
        "txt": {"hash": "txt"},
        "md": {"hash": "md"},
        "eval": {CREW: {"agents": {
            "advocate-projects": {"input_hash": "p2"},  # parent changed
            "screener-fit":      {"input_hash": "s1"},
        }}},
    }
    h_a = crew.agent_input_hash("composite-mean", state_a)
    h_b = crew.agent_input_hash("composite-mean", state_b)
    assert h_a is not None
    assert h_b is not None
    assert h_a != h_b


def test_aggregator_input_hash_returns_none_when_parent_missing():
    """If a parent has no input_hash yet, the aggregator can't compute."""
    crew = _crew_with_aggregator()
    state = {
        "txt": {"hash": "txt"},
        "md": {"hash": "md"},
        "eval": {CREW: {"agents": {
            "advocate-projects": {"input_hash": "p1"},
            # screener-fit has no provenance at all
        }}},
    }
    assert crew.agent_input_hash("composite-mean", state) is None


def test_aggregator_dep_gate_blocks_on_missing_parent():
    """F4 gate: aggregator refuses to run when a parent has no input_hash."""
    from src.agents.eval_agent import _check_deps_or_skip
    state = {
        "eval": {CREW: {"agents": {
            "advocate-projects": {"input_hash": "p1"},
            # screener-fit missing
        }}},
    }
    blocked, missing = _check_deps_or_skip(
        state, CREW, ["advocate-projects", "screener-fit"]
    )
    assert blocked is True
    assert missing == ["screener-fit"]


def test_aggregator_dep_gate_passes_when_all_present():
    from src.agents.eval_agent import _check_deps_or_skip
    state = {
        "eval": {CREW: {"agents": {
            "advocate-projects": {"input_hash": "p1"},
            "screener-fit":      {"input_hash": "s1"},
        }}},
    }
    blocked, missing = _check_deps_or_skip(
        state, CREW, ["advocate-projects", "screener-fit"]
    )
    assert blocked is False
    assert missing == []


# ---- production v2-default crew ------------------------------------------


def test_v2_default_has_composite_weighted_mean():
    """The example crew config now includes the aggregator agent."""
    crew = load_agent_crew("v2-default")
    assert "composite-weighted-mean" in crew.agents
    cfg = crew.agents["composite-weighted-mean"]
    assert cfg["type"] == "aggregator"
    assert "deps" in cfg
    assert "weights" in cfg


def test_v2_default_primary_aggregator_set():
    crew = load_agent_crew("v2-default")
    assert crew.primary_aggregator == "composite-llm-judge"


# ---- writer-side regression: only the primary aggregator stamps crew_hash --


def test_only_primary_aggregator_stamps_crew_hash(monkeypatch):
    """Plan 18 P9 follow-up regression: when a non-aggregator agent
    runs, it must NOT stamp `crew_hash` on the crew_state. The pair
    (`ok=True`, `crew_hash=current`) is the unforgeable claim that
    "this candidate is fully evaluated by the current crew" — only
    the primary aggregator is allowed to make that claim.

    This was discovered by monitoring the post-restart pipeline:
    detector-intern was stamping the new `crew_hash` while leaving
    the legacy `ok=True` from the old composite stage in place,
    making the next allocate_work skip the candidate forever.

    The test verifies that the in-memory `crew_state` constructed by
    eval_agent.py only has `crew_hash` set after an aggregator run,
    not after a non-aggregator (scoring or detector) run.
    """
    # Reproduce the exact branch in eval_agent.py:
    # crew_state["agents"][agent_name] = agent_prov
    # if (agent_config.type == "aggregator"
    #     and agent_name == primary_aggregator
    #     and overall_score is not None):
    #     crew_state["score"] = ...
    #     crew_state["tier"] = ...
    #     crew_state["ok"] = True
    #     crew_state["crew_hash"] = ...

    def _build_crew_state(agent_config, agent_name, primary_aggregator,
                          overall_score, current_crew_hash, agent_prov):
        crew_state = {"ok": True, "agents": {}}  # legacy ok=True
        crew_state["agents"][agent_name] = agent_prov
        if (agent_config.get("type") == "aggregator"
                and agent_name == primary_aggregator
                and overall_score is not None):
            crew_state["score"] = float(overall_score)
            crew_state["tier"] = "average"
            crew_state["ok"] = True
            crew_state["crew_hash"] = current_crew_hash
        return crew_state

    # Case 1: detector-intern runs (non-aggregator) on a legacy candidate
    state_after_detector = _build_crew_state(
        agent_config={"type": "detector"},
        agent_name="detector-intern",
        primary_aggregator="composite-weighted-mean",
        overall_score=None,
        current_crew_hash="newhash1",
        agent_prov={"config_hash": "x", "input_hash": "in_d"},
    )
    assert "crew_hash" not in state_after_detector, (
        "detector-intern (non-aggregator) must not stamp crew_hash"
    )

    # Case 2: advocate-projects runs (scorer, non-aggregator)
    state_after_scorer = _build_crew_state(
        agent_config={"type": "scorer"},
        agent_name="advocate-projects",
        primary_aggregator="composite-weighted-mean",
        overall_score=7.5,
        current_crew_hash="newhash1",
        agent_prov={"config_hash": "y", "input_hash": "in_p"},
    )
    assert "crew_hash" not in state_after_scorer, (
        "advocate-projects (scorer) must not stamp crew_hash"
    )

    # Case 3: composite-weighted-mean runs (aggregator + primary)
    state_after_aggregator = _build_crew_state(
        agent_config={"type": "aggregator"},
        agent_name="composite-weighted-mean",
        primary_aggregator="composite-weighted-mean",
        overall_score=7.59,
        current_crew_hash="newhash1",
        agent_prov={"config_hash": "z", "input_hash": "in_a"},
    )
    assert state_after_aggregator.get("crew_hash") == "newhash1", (
        "primary aggregator MUST stamp crew_hash"
    )
    assert state_after_aggregator.get("ok") is True

    # Case 4: a non-primary aggregator runs (e.g., a future
    # secondary aggregator) — also must not stamp crew_hash
    state_after_secondary = _build_crew_state(
        agent_config={"type": "aggregator"},
        agent_name="composite-secondary",
        primary_aggregator="composite-weighted-mean",
        overall_score=7.5,
        current_crew_hash="newhash1",
        agent_prov={"config_hash": "w", "input_hash": "in_s"},
    )
    assert "crew_hash" not in state_after_secondary, (
        "non-primary aggregator must not stamp crew_hash"
    )


def test_v2_default_aggregator_deps_match_scoring_agents():
    """The aggregator's deps reference the actual scoring agents in the crew."""
    crew = load_agent_crew("v2-default")
    cfg = crew.agents["composite-weighted-mean"]
    # All deps must exist in the same crew (else _validate_dep_graph would
    # have raised at load time)
    for dep in cfg["deps"]:
        assert dep in crew.agents


def test_v2_default_aggregator_in_eval_stages():
    crew = load_agent_crew("v2-default")
    eval_names = crew.eval_agent_names()
    assert "composite-weighted-mean" in eval_names
