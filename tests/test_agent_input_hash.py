"""Deep coverage for the transitive `agent_input_hash` and dep-graph
validation in `src/agent_crews.py` (plan 18, F1).

These complement the higher-level invariants in
`tests/test_execution_invariants.py` with edge cases and the full state
matrix that the implementation has to handle.
"""

from __future__ import annotations

import pytest

from src.agent_crews import AgentCrew, _validate_dep_graph


CREW = "v2-default"


def _crew(agents: dict[str, dict]) -> AgentCrew:
    return AgentCrew({"name": CREW, "agents": agents, "ranking": {}})


def _state(agents_prov: dict[str, dict] | None = None,
           txt_hash: str = "txt00001",
           md_hash: str = "md000001") -> dict:
    return {
        "txt": {"ok": True, "hash": txt_hash},
        "md": {"ok": True, "hash": md_hash},
        "eval": {CREW: {"agents": agents_prov or {}}},
    }


# ---- agent_input_hash: deterministic and content-sensitive -----------------


def test_input_hash_deterministic_across_calls():
    crew = _crew({"a": {"name": "a"}})
    state = _state()
    h1 = crew.agent_input_hash("a", state)
    h2 = crew.agent_input_hash("a", state)
    h3 = crew.agent_input_hash("a", state)
    assert h1 == h2 == h3


def test_input_hash_changes_when_resume_txt_changes():
    crew = _crew({"a": {"name": "a"}})
    h1 = crew.agent_input_hash("a", _state(txt_hash="txt00001"))
    h2 = crew.agent_input_hash("a", _state(txt_hash="txt99999"))
    assert h1 != h2


def test_input_hash_changes_when_resume_md_changes():
    crew = _crew({"a": {"name": "a"}})
    h1 = crew.agent_input_hash("a", _state(md_hash="md000001"))
    h2 = crew.agent_input_hash("a", _state(md_hash="md999999"))
    assert h1 != h2


def test_input_hash_unchanged_when_unrelated_state_changes():
    """Adding unrelated state keys shouldn't change the hash."""
    crew = _crew({"a": {"name": "a"}})
    s1 = _state()
    s2 = _state()
    s2["unrelated_field"] = "anything"
    s2["screen"] = {CREW: {"ok": True, "tier": "average"}}
    assert crew.agent_input_hash("a", s1) == crew.agent_input_hash("a", s2)


def test_input_hash_includes_own_agent_name():
    """Two agents with identical config but different names get different hashes."""
    crew = _crew({"a": {"name": "a"}, "b": {"name": "b"}})
    state = _state()
    h_a = crew.agent_input_hash("a", state)
    h_b = crew.agent_input_hash("b", state)
    assert h_a != h_b


# ---- agent_input_hash: dep traversal --------------------------------------


def test_input_hash_with_no_deps_does_not_consult_parent_state():
    """An agent with empty deps ignores agent provenance entirely."""
    crew = _crew({"a": {"name": "a"}})
    s_empty = _state()
    s_with_others = _state({"other": {"input_hash": "deadbeef"}})
    assert crew.agent_input_hash("a", s_empty) == crew.agent_input_hash("a", s_with_others)


def test_input_hash_changes_when_parent_input_hash_changes():
    """The R1 invariant: parent input_hash flowing into child."""
    crew = _crew({
        "parent": {"name": "parent"},
        "child": {"name": "child", "deps": ["parent"]},
    })
    h1 = crew.agent_input_hash("child", _state({"parent": {"input_hash": "p1"}}))
    h2 = crew.agent_input_hash("child", _state({"parent": {"input_hash": "p2"}}))
    assert h1 != h2


def test_input_hash_returns_none_when_parent_provenance_missing():
    crew = _crew({
        "parent": {"name": "parent"},
        "child": {"name": "child", "deps": ["parent"]},
    })
    # Parent has no provenance entry at all
    h = crew.agent_input_hash("child", _state({}))
    assert h is None


def test_input_hash_falls_back_to_parent_config_hash():
    """Backward compat: a parent with only `config_hash` (legacy pre-F1
    provenance) is treated as if it had `input_hash = config_hash`. The
    child's input_hash is computable AND distinct from the no-parent
    case, so cascading invalidation still works when the parent later
    re-runs and gets a real input_hash."""
    crew = _crew({
        "parent": {"name": "parent"},
        "child": {"name": "child", "deps": ["parent"]},
    })
    # Legacy parent: only config_hash present
    h_legacy = crew.agent_input_hash(
        "child", _state({"parent": {"config_hash": "legcfg"}})
    )
    assert h_legacy is not None

    # When the parent later re-runs and writes a real input_hash, the
    # child's expected input_hash MUST change (cascading invalidation).
    h_after = crew.agent_input_hash(
        "child",
        _state({"parent": {"config_hash": "legcfg", "input_hash": "newrun"}}),
    )
    assert h_after is not None
    assert h_after != h_legacy

    # And input_hash takes precedence over config_hash when both exist
    # (so a parent that's been re-run with the same config but a fresh
    # transitive context still flows through).
    h_only_input = crew.agent_input_hash(
        "child", _state({"parent": {"input_hash": "newrun"}})
    )
    assert h_only_input == h_after


def test_input_hash_returns_none_when_parent_has_no_provenance_at_all():
    """If a parent has neither `input_hash` nor `config_hash`, the child
    is genuinely blocked — that's a parent that has never run."""
    crew = _crew({
        "parent": {"name": "parent"},
        "child": {"name": "child", "deps": ["parent"]},
    })
    # Parent prov exists but is empty (e.g. half-written entry)
    h = crew.agent_input_hash("child", _state({"parent": {}}))
    assert h is None


def test_input_hash_dep_order_independent():
    """Listing deps in [a, b] vs [b, a] should produce the same hash —
    deps are sorted internally."""
    crew_ab = _crew({
        "a": {"name": "a"},
        "b": {"name": "b"},
        "child": {"name": "child", "deps": ["a", "b"]},
    })
    crew_ba = _crew({
        "a": {"name": "a"},
        "b": {"name": "b"},
        "child": {"name": "child", "deps": ["b", "a"]},
    })
    state = _state({"a": {"input_hash": "aaa"}, "b": {"input_hash": "bbb"}})
    assert crew_ab.agent_input_hash("child", state) == crew_ba.agent_input_hash("child", state)


def test_input_hash_includes_all_parent_hashes():
    """If a child has two parents and one parent's hash changes, the child
    must update."""
    crew = _crew({
        "p1": {"name": "p1"},
        "p2": {"name": "p2"},
        "child": {"name": "child", "deps": ["p1", "p2"]},
    })
    base = _state({"p1": {"input_hash": "p1a"}, "p2": {"input_hash": "p2a"}})
    flipped_p1 = _state({"p1": {"input_hash": "p1b"}, "p2": {"input_hash": "p2a"}})
    flipped_p2 = _state({"p1": {"input_hash": "p1a"}, "p2": {"input_hash": "p2b"}})
    h_base = crew.agent_input_hash("child", base)
    h_p1 = crew.agent_input_hash("child", flipped_p1)
    h_p2 = crew.agent_input_hash("child", flipped_p2)
    assert h_base != h_p1
    assert h_base != h_p2
    assert h_p1 != h_p2


def test_input_hash_returns_none_for_unknown_agent():
    crew = _crew({"a": {"name": "a"}})
    assert crew.agent_input_hash("not-a-real-agent", _state()) is None


def test_input_hash_handles_none_state():
    """Should not crash when called with None state."""
    crew = _crew({"a": {"name": "a"}})
    h = crew.agent_input_hash("a", None)
    assert h is not None  # Just config_hash, no resume contribution


# ---- _validate_dep_graph: cycles ------------------------------------------


def test_no_cycle_passes():
    # Linear chain a → b → c
    _validate_dep_graph({
        "a": {"name": "a"},
        "b": {"name": "b", "deps": ["a"]},
        "c": {"name": "c", "deps": ["b"]},
    })


def test_diamond_passes():
    # a → b → d
    # a → c → d
    _validate_dep_graph({
        "a": {"name": "a"},
        "b": {"name": "b", "deps": ["a"]},
        "c": {"name": "c", "deps": ["a"]},
        "d": {"name": "d", "deps": ["b", "c"]},
    })


def test_self_loop_rejected():
    with pytest.raises(ValueError, match="Cycle"):
        _validate_dep_graph({"a": {"name": "a", "deps": ["a"]}})


def test_two_node_cycle_rejected():
    with pytest.raises(ValueError, match="Cycle"):
        _validate_dep_graph({
            "a": {"name": "a", "deps": ["b"]},
            "b": {"name": "b", "deps": ["a"]},
        })


def test_three_node_cycle_rejected():
    with pytest.raises(ValueError, match="Cycle"):
        _validate_dep_graph({
            "a": {"name": "a", "deps": ["b"]},
            "b": {"name": "b", "deps": ["c"]},
            "c": {"name": "c", "deps": ["a"]},
        })


def test_disconnected_components_pass():
    # Two independent dep chains, no shared vertices
    _validate_dep_graph({
        "a1": {"name": "a1"},
        "a2": {"name": "a2", "deps": ["a1"]},
        "b1": {"name": "b1"},
        "b2": {"name": "b2", "deps": ["b1"]},
    })


def test_cycle_in_one_component_rejected():
    with pytest.raises(ValueError, match="Cycle"):
        _validate_dep_graph({
            "ok1": {"name": "ok1"},
            "bad1": {"name": "bad1", "deps": ["bad2"]},
            "bad2": {"name": "bad2", "deps": ["bad1"]},
        })


# ---- _validate_dep_graph: missing references -------------------------------


def test_undefined_dep_rejected():
    with pytest.raises(ValueError, match="not in the crew"):
        _validate_dep_graph({"a": {"name": "a", "deps": ["nonexistent"]}})


def test_one_valid_one_invalid_dep_rejected():
    with pytest.raises(ValueError, match="not in the crew"):
        _validate_dep_graph({
            "a": {"name": "a"},
            "b": {"name": "b", "deps": ["a", "ghost"]},
        })


def test_empty_deps_passes():
    _validate_dep_graph({
        "a": {"name": "a"},
        "b": {"name": "b", "deps": []},
        "c": {"name": "c"},  # no deps key at all
    })


def test_real_v2_default_crew_loads():
    """The actual v2-default crew config loads without error.

    This is the regression check for adding cycle/dep validation to the
    AgentCrew constructor — current crews shouldn't suddenly start
    failing.
    """
    from src.agent_crews import load_agent_crew
    crew = load_agent_crew("v2-default")
    assert len(crew.agents) >= 5
    # No cycles or missing deps in the sample crew
