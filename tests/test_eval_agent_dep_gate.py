"""Deep coverage for `_check_deps_or_skip` and
`_candidate_health_check` in `src/agents/eval_agent.py`.

`_check_deps_or_skip` (plan 18 P4 / F4 / R4) refuses to run an agent
when any declared parent has no valid provenance. The check happens
BEFORE the LLM call so no work is wasted.

`_candidate_health_check` (plan 18 P9 follow-up) is the higher-level
fail-fast gate. Before the dep gate even runs, the worker checks
whether the candidate has ANY broken-data shape on ANY agent in the
crew. If yes, the candidate is dead for this crew until the broken
agent is recovered. No further dependent agents run on it. The
aggregator is never even attempted.
"""

from __future__ import annotations

from src.agents.eval_agent import _check_deps_or_skip, _candidate_health_check


CREW = "v2-default"


def _state(agents_prov: dict[str, dict] | None = None) -> dict:
    return {
        "txt": {"ok": True, "hash": "txt00001"},
        "md": {"ok": True, "hash": "md000001"},
        "eval": {CREW: {"agents": agents_prov or {}}},
    }


# ---- empty deps: never blocked ---------------------------------------------


def test_no_deps_never_blocked():
    """An agent with no deps never gets blocked."""
    blocked, missing = _check_deps_or_skip(_state(), CREW, [])
    assert blocked is False
    assert missing == []


def test_empty_deps_with_provenance_present():
    """No deps + provenance for other agents → still not blocked."""
    blocked, missing = _check_deps_or_skip(
        _state({"some_agent": {"input_hash": "x"}}), CREW, []
    )
    assert blocked is False
    assert missing == []


# ---- single dep cases ------------------------------------------------------


def test_single_dep_with_no_provenance_blocks():
    blocked, missing = _check_deps_or_skip(_state(), CREW, ["parent"])
    assert blocked is True
    assert missing == ["parent"]


def test_single_dep_with_legacy_config_hash_passes():
    """Backward compat: a parent with only `config_hash` (legacy pre-F1
    provenance) counts as a valid dep. Aggregators on legacy candidates
    must be allowed to run; cascading invalidation still works because
    when the parent re-runs and writes a real input_hash, the child's
    expected input_hash changes too."""
    blocked, missing = _check_deps_or_skip(
        _state({"parent": {"config_hash": "x", "overall_score": 7.5}}),
        CREW, ["parent"]
    )
    assert blocked is False
    assert missing == []


def test_single_dep_with_empty_provenance_blocks():
    """A truly empty provenance (no input_hash AND no config_hash) is
    still blocked — that's a parent that has never written anything."""
    blocked, missing = _check_deps_or_skip(
        _state({"parent": {}}), CREW, ["parent"]
    )
    assert blocked is True
    assert missing == ["parent"]


def test_single_dep_with_input_hash_passes():
    blocked, missing = _check_deps_or_skip(
        _state({"parent": {"input_hash": "p1"}}), CREW, ["parent"]
    )
    assert blocked is False
    assert missing == []


def test_single_dep_with_empty_input_hash_and_no_config_hash_blocks():
    """Empty input_hash AND no config_hash → still blocked."""
    blocked, missing = _check_deps_or_skip(
        _state({"parent": {"input_hash": ""}}), CREW, ["parent"]
    )
    assert blocked is True
    assert missing == ["parent"]


def test_single_dep_with_empty_input_hash_but_legacy_config_hash_passes():
    """Empty input_hash + legacy config_hash → falls back to config_hash
    (the parent has legacy provenance and is valid)."""
    blocked, missing = _check_deps_or_skip(
        _state({"parent": {"input_hash": "", "config_hash": "legcfg"}}),
        CREW, ["parent"],
    )
    assert blocked is False
    assert missing == []


# ---- multiple deps ---------------------------------------------------------


def test_all_deps_present_passes():
    blocked, missing = _check_deps_or_skip(
        _state({"a": {"input_hash": "ha"}, "b": {"input_hash": "hb"}}),
        CREW, ["a", "b"]
    )
    assert blocked is False
    assert missing == []


def test_one_of_two_deps_missing_blocks():
    blocked, missing = _check_deps_or_skip(
        _state({"a": {"input_hash": "ha"}}),  # b is missing
        CREW, ["a", "b"]
    )
    assert blocked is True
    assert missing == ["b"]


def test_all_of_two_deps_missing_blocks():
    blocked, missing = _check_deps_or_skip(_state(), CREW, ["a", "b"])
    assert blocked is True
    assert set(missing) == {"a", "b"}


def test_dep_order_preserved_in_missing_list():
    """Missing list reflects the order in which deps were declared."""
    blocked, missing = _check_deps_or_skip(
        _state({"middle": {"input_hash": "m"}}),
        CREW, ["first", "middle", "last"]
    )
    assert blocked is True
    assert missing == ["first", "last"]


# ---- crew isolation --------------------------------------------------------


def test_dep_in_different_crew_does_not_satisfy():
    """A parent's input_hash in v1-default does not satisfy a dep on
    v2-default — crews are isolated."""
    state = {
        "txt": {"ok": True, "hash": "x"},
        "md": {"ok": True, "hash": "y"},
        "eval": {
            "v1-default": {"agents": {"parent": {"input_hash": "v1hash"}}},
            "v2-default": {"agents": {}},
        },
    }
    blocked, missing = _check_deps_or_skip(state, "v2-default", ["parent"])
    assert blocked is True
    assert missing == ["parent"]


# ---- malformed state -------------------------------------------------------


def test_state_missing_eval_block_blocks():
    """If `state.eval` doesn't exist at all, all deps are missing."""
    blocked, missing = _check_deps_or_skip(
        {"txt": {"ok": True}}, CREW, ["parent"]
    )
    assert blocked is True
    assert "parent" in missing


def test_state_missing_crew_block_blocks():
    """If `state.eval.{crew}` doesn't exist, all deps are missing."""
    blocked, missing = _check_deps_or_skip(
        {"eval": {"some-other-crew": {"agents": {"parent": {"input_hash": "x"}}}}},
        CREW, ["parent"]
    )
    assert blocked is True


def test_none_state_blocks():
    """A None state is treated as empty — all deps missing."""
    blocked, missing = _check_deps_or_skip(None, CREW, ["parent"])
    assert blocked is True
    assert missing == ["parent"]


# ============================================================================
# _candidate_health_check (plan 18 P9 follow-up — fail-fast at allocation)
# ============================================================================


def test_health_check_passes_on_clean_candidate():
    """Healthy candidate with valid scoring agents → not broken."""
    state = _state({
        "advocate-projects": {
            "overall_score": 7.5,
            "scores": {"a": 7.0, "b": 8.0},
            "config_hash": "abc",
        },
        "screener-fit": {
            "overall_score": 6.8,
            "scores": {"x": 6.5, "y": 7.0},
            "config_hash": "def",
        },
    })
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is False
    assert agent == ""
    assert reason == ""


def test_health_check_passes_on_empty_candidate():
    """Brand-new candidate with no agent provenance yet — not broken,
    just hasn't been processed. The dep gate handles 'needs to run'."""
    state = _state({})
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is False


def test_health_check_passes_on_none_state():
    """Defensive: None state → not broken, just empty."""
    broken, agent, reason = _candidate_health_check(None, CREW)
    assert broken is False


def test_health_check_passes_on_mixed_done_and_pending():
    """Some agents done, some not yet run → not broken. Pending
    agents have no overall_score yet; that's fine."""
    state = _state({
        "advocate-projects": {
            "overall_score": 7.5,
            "scores": {"a": 7.0, "b": 8.0},
        },
        "screener-fit": {},  # not yet run
    })
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is False


def test_health_check_passes_on_detector_with_valid_bool():
    """Detector entries don't have overall_score by design — they
    have a `detected` boolean. Should pass health check."""
    state = _state({
        "advocate-projects": {"overall_score": 7.5, "scores": {"a": 7.0}},
        "detector-intern": {"detected": False, "config_hash": "x"},
    })
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is False


# ---- broken: synth shapes (the bugs we found this session) ----------------


def test_health_check_flags_all_zero_synth():
    """The exact shape of candidates 1005 / 1006:
    overall=0.0 with all-0.0 scoring dimensions."""
    state = _state({
        "advocate-projects": {"overall_score": 7.5, "scores": {"a": 7.0}},
        "screener-quality": {
            "overall_score": 0.0,
            "scores": {"a": 0.0, "b": 0.0, "c": 0.0},
        },
    })
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is True
    assert agent == "screener-quality"
    assert "all scoring dimensions are exactly 0.0" in reason


def test_health_check_flags_all_five_synth():
    """The S1 lenient validator default-fill shape."""
    state = _state({
        "advocate-projects": {"overall_score": 7.5, "scores": {"a": 7.0}},
        "advocate-education": {
            "overall_score": 5.0,
            "scores": {"a": 5.0, "b": 5.0},
        },
    })
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is True
    assert agent == "advocate-education"
    assert "all scoring dimensions are exactly 5.0" in reason


def test_health_check_flags_empty_scores_synth():
    """The S6/S7/S8 screen.py fallback shape — overall=5.0 + empty
    scores dict — exactly the screener-fit shape on the 11 broken-data
    candidates from this session."""
    state = _state({
        "advocate-projects": {"overall_score": 7.5, "scores": {"a": 7.0}},
        "screener-fit": {
            "overall_score": 5.0,
            "scores": {},
            "source": "screen",
        },
    })
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is True
    assert agent == "screener-fit"
    assert "scores dict is empty" in reason


def test_health_check_flags_missing_scores_key():
    """Provenance with overall_score but no `scores` field at all."""
    state = _state({
        "advocate-projects": {"overall_score": 7.0},  # no scores key
    })
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is True
    assert agent == "advocate-projects"
    assert "scores dict missing" in reason


# ---- broken: explicit failure markers -------------------------------------


def test_health_check_flags_ok_false():
    """An agent that explicitly recorded `ok: false` is broken — even
    if other fields look superficially valid. The framework's
    write-time strict validator (plan 18 P3) writes this on parse
    failures and other detected errors."""
    state = _state({
        "advocate-projects": {
            "ok": False,
            "failure_reason": "JSONDecodeError on response",
            "config_hash": "abc",
        },
    })
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is True
    assert agent == "advocate-projects"
    assert "ok=false" in reason


def test_health_check_flags_non_dict_provenance():
    """If a provenance entry is somehow not a dict (corruption,
    serialization bug), flag as broken — never silently ignore."""
    state = {
        "eval": {CREW: {"agents": {"advocate-projects": "garbage string"}}},
    }
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is True
    assert agent == "advocate-projects"
    assert "not a dict" in reason


def test_health_check_flags_non_numeric_overall():
    state = _state({
        "advocate-projects": {
            "overall_score": "high",
            "scores": {"a": 7.0},
        },
    })
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is True
    assert agent == "advocate-projects"
    assert "not numeric" in reason


def test_health_check_flags_detector_with_non_bool():
    """A detector entry with `detected: 'maybe'` (or anything that's
    not True/False) is corrupt — flag."""
    state = _state({
        "detector-intern": {"detected": "maybe", "config_hash": "x"},
    })
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is True
    assert agent == "detector-intern"
    assert "non-boolean" in reason


# ---- broken: first-broken-wins (deterministic short-circuit) --------------


def test_health_check_returns_first_broken_agent_only():
    """When multiple agents are broken, the function returns the
    first one detected. The exact iteration order isn't guaranteed
    to be stable across Python versions but the FIRST one wins so
    the worker logs a single deterministic reason per skip."""
    state = _state({
        "advocate-projects": {
            "overall_score": 5.0,
            "scores": {"a": 5.0, "b": 5.0},  # synth all-5
        },
        "screener-fit": {
            "overall_score": 0.0,
            "scores": {"a": 0.0, "b": 0.0},  # also synth
        },
    })
    broken, agent, reason = _candidate_health_check(state, CREW)
    assert broken is True
    assert agent in ("advocate-projects", "screener-fit")
    # Whichever wins, the reason should match its shape
    if agent == "advocate-projects":
        assert "5.0" in reason
    else:
        assert "0.0" in reason


# ---- crew isolation -------------------------------------------------------


def test_health_check_only_inspects_named_crew():
    """Broken data in crew A must not block crew B."""
    state = {
        "eval": {
            "crew-a": {"agents": {
                "advocate-projects": {
                    "overall_score": 0.0,
                    "scores": {"a": 0.0, "b": 0.0},  # synth
                },
            }},
            "crew-b": {"agents": {
                "advocate-projects": {
                    "overall_score": 7.5,
                    "scores": {"a": 7.0, "b": 8.0},  # clean
                },
            }},
        },
    }
    # crew-a is broken
    broken_a, _, _ = _candidate_health_check(state, "crew-a")
    assert broken_a is True
    # crew-b is clean — should pass
    broken_b, _, _ = _candidate_health_check(state, "crew-b")
    assert broken_b is False
