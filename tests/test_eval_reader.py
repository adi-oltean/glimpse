"""Tests for src/eval_reader.py.

Focused on the agents_needing_eval contract used by the eval worker.
See docs/plans/16-has-eval-null-score-bug.md for the original bug, plus
docs/plans/18-execution-model-fixes.md F1 for the new transitive
input_hash gating that was added in P1 of plan 18.
"""

from src.eval_reader import agents_needing_eval
from src.agent_crews import AgentCrew

CREW = "v2-default"
AGENT = "detector-intern"
HASH = "40d6b76e"

CURRENT_HASHES = {AGENT: HASH}


def _state(prov: dict | None) -> dict:
    """Build a state dict with one detector-intern provenance entry (or none)."""
    if prov is None:
        return {"eval": {CREW: {"agents": {}}}}
    return {"eval": {CREW: {"agents": {AGENT: prov}}}}


def _needs(prov: dict | None) -> list[str]:
    return agents_needing_eval(
        1001, [AGENT], CURRENT_HASHES, crew=CREW, state=_state(prov)
    )


# ---- agents_needing_eval ----------------------------------------------------


def test_no_provenance_needs_eval():
    assert _needs(None) == [AGENT]


def test_v1_legacy_no_overall_score_field_needs_eval():
    """Provenance entry without an overall_score field at all → needs eval.

    This is the v1 legacy shape: detector-intern wrote provenance with
    metadata only (no scores), and some candidates were stuck in this
    state until plan 16. The bug was that has_eval treated these as done.
    """
    prov = {
        "config_hash": HASH,
        "config_path": f"glimpse-config/agents/{AGENT}.yaml",
        "output_path": f"evaluations/{CREW}/{AGENT}_{HASH}.yaml",
        "model": "unknown",
        "blind": True,
        # NO overall_score field
    }
    assert _needs(prov) == [AGENT]


def test_explicit_null_overall_score_needs_eval():
    prov = {"config_hash": HASH, "overall_score": None}
    assert _needs(prov) == [AGENT]


def test_numeric_score_is_done():
    prov = {"config_hash": HASH, "overall_score": 7.5}
    assert _needs(prov) == []


def test_zero_score_is_done():
    """overall_score: 0.0 → done. Must use `is None` not falsy check.

    A candidate may legitimately score 0 on a detector. Treating 0.0 as
    "missing" would re-evaluate them forever.
    """
    prov = {"config_hash": HASH, "overall_score": 0.0}
    assert _needs(prov) == []


def test_stale_config_hash_needs_eval():
    """Config changed since last run → needs re-eval, even with a real score."""
    prov = {"config_hash": "old1234", "overall_score": 7.5}
    assert _needs(prov) == [AGENT]


# ---- detector framework (plan 17) ------------------------------------------


def test_detector_provenance_with_detected_true_is_done():
    """Detector agent that ran and set detected=True is done, even with null overall_score.

    Detectors don't produce a numeric score — they set candidate.tags via the
    `detected` field. agents_needing_eval must treat this as complete.
    """
    prov = {"config_hash": HASH, "detected": True}
    assert _needs(prov) == []


def test_detector_provenance_with_detected_false_is_done():
    """detected=False is also a valid 'we ran it, candidate is not in this category' result."""
    prov = {"config_hash": HASH, "detected": False}
    assert _needs(prov) == []


def test_detector_with_neither_score_nor_detected_needs_run():
    """The empty-eval-yaml case: provenance exists but neither signal is set."""
    prov = {"config_hash": HASH}  # no overall_score, no detected
    assert _needs(prov) == [AGENT]


def test_detector_with_stale_hash_needs_run_even_with_detected():
    """If the config changed, even a previously-run detector needs to re-run."""
    prov = {"config_hash": "old1234", "detected": True}
    assert _needs(prov) == [AGENT]


# ---- worker call-pattern smoke test ----------------------------------------


# ---- F1 transitive input_hash gating (plan 18) -----------------------------


def _crew_with(agents: dict[str, dict]) -> AgentCrew:
    return AgentCrew({"name": CREW, "agents": agents, "ranking": {}})


def _state_with_resume(agents_prov: dict[str, dict] | None = None,
                       txt_hash: str = "txtaaaaa") -> dict:
    """Build a state dict with txt content hash + agent provenance."""
    return {
        "txt": {"ok": True, "hash": txt_hash},
        "md": {"ok": True, "hash": "md0aaaaa"},
        "eval": {CREW: {"agents": agents_prov or {}}},
    }


def test_input_hash_match_is_done():
    """When crew_obj is provided AND provenance has matching input_hash,
    the agent is treated as done — no need for legacy config_hash check."""
    crew = _crew_with({AGENT: {"name": AGENT}})
    state = _state_with_resume()
    expected = crew.agent_input_hash(AGENT, state)
    state["eval"][CREW]["agents"][AGENT] = {"input_hash": expected}
    needed = agents_needing_eval(
        1001, [AGENT], CURRENT_HASHES, crew=CREW, state=state, crew_obj=crew
    )
    assert needed == []


def test_input_hash_mismatch_needs_eval():
    """Stale input_hash → agent re-runs."""
    crew = _crew_with({AGENT: {"name": AGENT}})
    state = _state_with_resume()
    state["eval"][CREW]["agents"][AGENT] = {"input_hash": "stale1"}
    needed = agents_needing_eval(
        1001, [AGENT], CURRENT_HASHES, crew=CREW, state=state, crew_obj=crew
    )
    assert needed == [AGENT]


def test_input_hash_invalidates_when_resume_changes():
    """Same agent provenance, different resume → agent re-runs."""
    crew = _crew_with({AGENT: {"name": AGENT}})
    state_v1 = _state_with_resume(txt_hash="txtaaaaa")
    expected_v1 = crew.agent_input_hash(AGENT, state_v1)

    # Stamp provenance with v1's input_hash
    state_v2 = _state_with_resume(txt_hash="txtbbbbb")
    state_v2["eval"][CREW]["agents"][AGENT] = {"input_hash": expected_v1}

    # Under v2's state, the expected hash is different → mismatch → needs eval
    needed = agents_needing_eval(
        1001, [AGENT], CURRENT_HASHES, crew=CREW, state=state_v2, crew_obj=crew
    )
    assert needed == [AGENT]


def test_legacy_provenance_falls_back_to_config_hash():
    """If provenance has no input_hash field, the legacy config_hash check
    is used (backward compat — no forced re-run after deploy)."""
    crew = _crew_with({AGENT: {"name": AGENT}})
    state = _state_with_resume()
    # Legacy entry: has config_hash matching current, no input_hash
    state["eval"][CREW]["agents"][AGENT] = {
        "config_hash": crew.agent_hashes()[AGENT],
        "overall_score": 7.5,
    }
    needed = agents_needing_eval(
        1001, [AGENT], crew.agent_hashes(), crew=CREW, state=state, crew_obj=crew
    )
    assert needed == []


def test_legacy_provenance_with_stale_config_hash_still_needs_eval():
    """Legacy entries with stale config_hash still trigger re-eval."""
    crew = _crew_with({AGENT: {"name": AGENT}})
    state = _state_with_resume()
    state["eval"][CREW]["agents"][AGENT] = {
        "config_hash": "old-different-hash",
        "overall_score": 7.5,
    }
    needed = agents_needing_eval(
        1001, [AGENT], crew.agent_hashes(), crew=CREW, state=state, crew_obj=crew
    )
    assert needed == [AGENT]


def test_no_crew_obj_uses_legacy_path():
    """Without crew_obj, behavior is identical to pre-F1."""
    state = _state_with_resume()
    state["eval"][CREW]["agents"][AGENT] = {
        "config_hash": HASH,
        "overall_score": 7.5,
    }
    needed = agents_needing_eval(
        1001, [AGENT], CURRENT_HASHES, crew=CREW, state=state
    )
    assert needed == []


def test_legacy_parent_with_config_hash_unblocks_child_re_eval_check():
    """Backward compat: when a parent has only `config_hash` (legacy
    pre-F1 provenance), the child's `agent_input_hash` is computable
    (using the parent's config_hash as a fallback identifier). A child
    with a stored `input_hash` that doesn't match the new expected one
    is correctly returned as needing eval — no longer silently skipped."""
    crew = _crew_with({
        "parent": {"name": "parent"},
        "child": {"name": "child", "deps": ["parent"]},
    })
    state = _state_with_resume({
        "parent": {"config_hash": "x"},  # legacy parent
        "child": {"input_hash": "stale"},
    })
    needed = agents_needing_eval(
        1001, ["child"],
        crew.agent_hashes(), crew=CREW, state=state, crew_obj=crew
    )
    # Child's stale input_hash doesn't match expected (which now includes
    # parent's config_hash) → returned as needing eval.
    assert needed == ["child"]


def test_truly_missing_parent_silently_skips_child():
    """If a parent has no provenance at all (neither input_hash nor
    config_hash), the child's `agent_input_hash` returns None. The
    eval_reader treats this as 'can't decide, skip silently' — the
    worker's F4 dep gating handles the actual block."""
    crew = _crew_with({
        "parent": {"name": "parent"},
        "child": {"name": "child", "deps": ["parent"]},
    })
    state = _state_with_resume({
        "parent": {},  # truly empty: no input_hash, no config_hash
        "child": {"input_hash": "stale"},
    })
    needed = agents_needing_eval(
        1001, ["child"],
        crew.agent_hashes(), crew=CREW, state=state, crew_obj=crew
    )
    assert needed == []


def test_worker_skip_pattern_handles_all_cases():
    """Mirrors the eval_agent.py:127 call: `if agent not in needing_eval: skip`.

    Guards against re-introducing has_eval or any other "looks done but isn't"
    helper. Every state where the worker should re-run must NOT be in the
    "skip" set, and every state where it should skip must be.
    """
    SKIP = "skip"
    RUN = "run"
    cases = [
        (None, RUN),
        ({"config_hash": HASH}, RUN),                              # no overall_score field, no detected
        ({"config_hash": HASH, "overall_score": None}, RUN),       # explicit null
        ({"config_hash": HASH, "overall_score": 0.0}, SKIP),       # legit zero
        ({"config_hash": HASH, "overall_score": 7.5}, SKIP),       # normal
        ({"config_hash": "old1234", "overall_score": 7.5}, RUN),   # stale hash
        # Detector cases (plan 17)
        ({"config_hash": HASH, "detected": True}, SKIP),           # detector ran, true
        ({"config_hash": HASH, "detected": False}, SKIP),          # detector ran, false
        ({"config_hash": "old1234", "detected": True}, RUN),       # detector stale hash
    ]
    for prov, expected in cases:
        needed = _needs(prov)
        worker_action = SKIP if AGENT not in needed else RUN
        assert worker_action == expected, (
            f"prov={prov} → worker {worker_action!r}, expected {expected!r}"
        )
