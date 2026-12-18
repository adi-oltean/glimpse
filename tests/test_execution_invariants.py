"""Pipeline execution model — invariant tests (the contract).

This file is the executable contract for the 10 rules in plan 18
(`docs/plans/18-execution-model-fixes.md`). Each rule has at least one test.
Tests for rules whose underlying code lands in a later phase are marked
`xfail(strict=True)` so the file commits cleanly today and each test
auto-flips from `xfailed` to `passed` when its phase lands. If a strict
xfail starts passing, pytest reports it as an error — that forces us to
remove the marker when we land the feature, keeping the contract honest.

See docs/plans/18-execution-model-fixes.md for the rule definitions.
See docs/specs/execution-model.md for the contract.

Tests are pure: no real LLM, no real StateDB, no real file system.
Synthetic state dicts and mocked helpers only.
"""

from __future__ import annotations

import pytest


# ---- existing code (works today) ------------------------------------------

from src.eval_reader import agents_needing_eval


# ---- helpers ---------------------------------------------------------------

CREW = "v2-default"


def _state(agents: dict[str, dict] | None = None) -> dict:
    """Build a synthetic candidate state dict with the given agent provenance."""
    return {
        "txt": {"ok": True, "hash": "txt00000"},
        "md": {"ok": True, "hash": "md000000"},
        "screen": {CREW: {"ok": True, "tier": "average"}},
        "eval": {CREW: {"agents": agents or {}}},
    }


def _prov(input_hash: str = "abc12345", config_hash: str = "cfg00001",
          overall_score: float | None = 7.5) -> dict:
    """Build a synthetic agent provenance entry."""
    return {
        "config_hash": config_hash,
        "input_hash": input_hash,
        "overall_score": overall_score,
        "scores": {"dim1": overall_score} if overall_score is not None else {},
        "at": "2026-04-07T00:00:00Z",
    }


# ============================================================================
# R1 — Transitive input_hash (Merkle DAG)
# Phase: P1 (F1)
# ============================================================================


def test_R1_input_hash_is_transitive():
    """Changing a parent's input_hash changes the child's expected input_hash."""
    from src.agent_crews import AgentCrew

    # A crew with two agents: parent → child via deps
    crew_data = {
        "name": CREW,
        "agents": {
            "parent": {"name": "parent", "type": "scorer"},
            "child": {"name": "child", "type": "scorer", "deps": ["parent"]},
        },
        "ranking": {},
    }
    crew = AgentCrew(crew_data)

    state_a = _state({"parent": _prov(input_hash="aaaaaaaa")})
    state_b = _state({"parent": _prov(input_hash="bbbbbbbb")})

    h_a = crew.agent_input_hash("child", state_a)
    h_b = crew.agent_input_hash("child", state_b)

    assert h_a != h_b, "child input_hash must change when parent input_hash changes"


def test_R1_input_hash_is_deterministic():
    """Same inputs → same input_hash, every time."""
    from src.agent_crews import AgentCrew

    crew_data = {
        "name": CREW,
        "agents": {"a": {"name": "a", "type": "scorer"}},
        "ranking": {},
    }
    crew = AgentCrew(crew_data)
    state = _state()
    h1 = crew.agent_input_hash("a", state)
    h2 = crew.agent_input_hash("a", state)
    assert h1 == h2


# ============================================================================
# R2 — done flags are verifiable caches; framework reports drift
# Phase: P7 (F8)
# ============================================================================


def test_R2_verifier_reports_drift_for_stale_pointer(tmp_path, monkeypatch):
    """The daily verifier detects a state.yaml input_hash that no longer
    matches the file system."""
    import src.candidate_paths as cp
    monkeypatch.setattr(cp, "CANDIDATES_BASE", tmp_path / "candidates")
    from src.agents.data_integrity_verifier import verify_candidate

    # Provenance points to an input_hash whose file does not exist
    state = _state({"a": _prov(input_hash="missing0")})
    drift = verify_candidate(1001, CREW, state)
    assert drift, "verifier must report when state.yaml pointer has no backing file"


def test_R2_verifier_never_auto_writes(tmp_path, monkeypatch):
    """The verifier reports only; it must never modify state.yaml or write
    to the object store."""
    import src.candidate_paths as cp
    monkeypatch.setattr(cp, "CANDIDATES_BASE", tmp_path / "candidates")
    from src.agents.data_integrity_verifier import verify_candidate

    state_before = _state({"a": _prov(input_hash="oldhash0")})
    state_after = {k: dict(v) if isinstance(v, dict) else v
                   for k, v in state_before.items()}
    verify_candidate(1001, CREW, state_after)
    # Re-deep-compare
    assert state_after.get("eval", {}).get(CREW, {}).get("agents") == \
        state_before.get("eval", {}).get(CREW, {}).get("agents"), \
        "verifier must not mutate state"


# ============================================================================
# R3 — Per-agent deps + cycle rejection
# Phase: P1 (F1) for cycle detection at crew load
# ============================================================================


def test_R3_cyclic_deps_rejected_at_load():
    """A crew with a cycle in its agent deps must fail to load."""
    from src.agent_crews import AgentCrew

    crew_data = {
        "name": CREW,
        "agents": {
            "a": {"name": "a", "deps": ["b"]},
            "b": {"name": "b", "deps": ["a"]},
        },
        "ranking": {},
    }
    with pytest.raises((ValueError, RuntimeError)):
        AgentCrew(crew_data)


def test_R3_undefined_dep_rejected_at_load():
    """A crew where an agent declares a dep that doesn't exist in the same
    crew must fail to load."""
    from src.agent_crews import AgentCrew

    crew_data = {
        "name": CREW,
        "agents": {"a": {"name": "a", "deps": ["nonexistent"]}},
        "ranking": {},
    }
    with pytest.raises((ValueError, RuntimeError)):
        AgentCrew(crew_data)


# ============================================================================
# R4 — Refuse to run if any dep parent has no valid provenance
# Phase: P4 (F4)
# ============================================================================


def test_R4_missing_parent_blocks_run():
    """Worker refuses to run a child agent when a declared parent has no
    provenance entry. No LLM call, no file write."""
    from src.agents.eval_agent import _check_deps_or_skip

    state = _state()  # parent has no provenance
    deps = ["parent"]
    blocked, missing = _check_deps_or_skip(state, CREW, deps)
    assert blocked is True
    assert "parent" in missing


# ============================================================================
# R5 — Append-only history (directory listing IS the history)
# Phase: P2 (F2)
# ============================================================================


def test_R5_multiple_input_hashes_coexist(tmp_path, monkeypatch):
    """Two different input_hashes for the same agent live as siblings in
    the agent's directory."""
    import src.candidate_paths as cp
    monkeypatch.setattr(cp, "CANDIDATES_BASE", tmp_path / "candidates")
    from src.eval_object_store import agent_run_path

    p1 = agent_run_path(1001, CREW, "advocate-projects", "x1y2")
    p2 = agent_run_path(1001, CREW, "advocate-projects", "x1y3")
    p1.parent.mkdir(parents=True, exist_ok=True)
    p1.write_text("first run")
    p2.write_text("second run")

    files = sorted(p1.parent.iterdir())
    assert len(files) == 2
    assert {f.name for f in files} == {"x1y2.yaml", "x1y3.yaml"}


# ============================================================================
# R6 — Old eval YAML files preserved as forensic archive
# Phase: P2 (F2) — implicit invariant
# ============================================================================


def test_R6_old_eval_layout_path_format_unchanged():
    """The old `evaluations/{crew}/{agent}_{config_hash}.yaml` format is
    still computed by `AgentCrew.eval_path`. New files go to a different
    path; old files are forensic and never read by the new framework but
    must remain on disk."""
    from src.agent_crews import AgentCrew

    crew_data = {
        "name": CREW,
        "agents": {"advocate-projects": {"name": "advocate-projects"}},
        "ranking": {},
    }
    crew = AgentCrew(crew_data)
    p = crew.eval_path(1001, "advocate-projects")
    # The old layout uses underscore-separated config_hash in the filename
    assert "advocate-projects_" in p.name
    assert p.suffix == ".yaml"


# ============================================================================
# R7 — Object store: same hash → same path → existence check
# Phase: P2 (F2)
# ============================================================================


def test_R7_existence_check_skips_redundant_work(tmp_path, monkeypatch):
    """If the per-(agent, input_hash) file already exists, the worker
    skips writing — same hash, same content, idempotent."""
    import src.candidate_paths as cp
    monkeypatch.setattr(cp, "CANDIDATES_BASE", tmp_path / "candidates")
    from src.eval_object_store import agent_run_path, write_run_if_new

    p = agent_run_path(1001, CREW, "advocate-projects", "x1y2")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("first content")

    written = write_run_if_new(1001, CREW, "advocate-projects", "x1y2", "second content")
    assert written is False, "must not overwrite existing file"
    assert p.read_text() == "first content"


def test_R7_done_check_is_file_existence(tmp_path, monkeypatch):
    """Done-ness for an agent on a candidate = the corresponding file
    exists at the path matching the current input_hash."""
    import src.candidate_paths as cp
    monkeypatch.setattr(cp, "CANDIDATES_BASE", tmp_path / "candidates")
    from src.eval_object_store import is_run_done, agent_run_path

    assert is_run_done(1001, CREW, "advocate-projects", "abc12345") is False
    p = agent_run_path(1001, CREW, "advocate-projects", "abc12345")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("dummy")
    assert is_run_done(1001, CREW, "advocate-projects", "abc12345") is True


def test_R7_cached_ok_invalidated_by_crew_hash_mismatch():
    """The cached `eval.{crew}.ok` shortcut in get_work is a derived view
    (R7), not a persisted decision. It is only trustworthy when the
    candidate's stored crew_hash matches the current crew_hash. Adding a
    new agent to a crew bumps the crew_hash, which auto-invalidates the
    shortcut and surfaces work for the new agent on already-finalized
    candidates."""
    from src.state_db import StateDB

    db = StateDB()
    db._save_to_disk = lambda *a, **kw: None
    db._candidates[7001] = {
        "screen": {CREW: {"ok": True, "tier": "average"}},
        "md": {"ok": True},
        "txt": {"ok": True},
        "eval": {CREW: {"ok": True, "crew_hash": "stale001"}},
    }
    db._recompute_global()

    # Stale shortcut: with no expected_crew_hash, candidate is skipped
    assert 7001 not in db.get_work("eval", crew=CREW)
    # With current crew_hash, shortcut is invalidated → candidate is queued
    assert 7001 in db.get_work(
        "eval", crew=CREW, expected_crew_hash="newhash1",
    )


# ============================================================================
# R8 — Concurrent writers: per-file fcntl lock; second writer discards
# Phase: P2 (F2)
# ============================================================================


def test_R8_concurrent_writes_serialize_via_lock(tmp_path, monkeypatch):
    """Two writers to the same (agent, input_hash) serialize via the lock;
    the second sees the file already exists and discards."""
    import src.candidate_paths as cp
    monkeypatch.setattr(cp, "CANDIDATES_BASE", tmp_path / "candidates")
    from src.eval_object_store import write_run_with_lock, agent_run_path

    path = agent_run_path(1001, CREW, "advocate-projects", "x1y2")

    r1 = write_run_with_lock(path, "first writer content")
    r2 = write_run_with_lock(path, "second writer content")
    assert r1 is True  # first wrote
    assert r2 is False  # second discarded
    assert path.read_text() == "first writer content"


# ============================================================================
# R9 — Parallelism: disjoint files for different agents
# Phase: P2 (F2) — implicit
# ============================================================================


def test_R9_different_agents_write_disjoint_paths(tmp_path, monkeypatch):
    """Two workers writing different agents on the same candidate write to
    completely disjoint paths — no shared parent file."""
    import src.candidate_paths as cp
    monkeypatch.setattr(cp, "CANDIDATES_BASE", tmp_path / "candidates")
    from src.eval_object_store import agent_run_path

    p1 = agent_run_path(1001, CREW, "advocate-projects", "x1y2")
    p2 = agent_run_path(1001, CREW, "screener-quality", "q3q4")
    assert p1 != p2
    assert p1.parent != p2.parent  # different agent directories


# ============================================================================
# R10 — .pause / .kill control files (four variants)
# Phase: P6 (F7)
# ============================================================================


def test_R10_pause_global_makes_loop_sleep(tmp_path):
    """Global `.pause` file makes `should_pause()` return True; should NOT
    make `should_kill()` return True."""
    from src.shutdown import should_pause, should_kill

    pause_file = tmp_path / ".pause"
    pause_file.touch()
    assert should_pause(rec_data_dir=tmp_path) is True
    assert should_kill(rec_data_dir=tmp_path) is False


def test_R10_pause_per_stage_only_affects_that_stage(tmp_path):
    """`.pause.{stage}` makes that stage pause; other stages keep running."""
    from src.shutdown import should_pause

    (tmp_path / ".pause.eval-detector-intern").touch()
    assert should_pause("eval-detector-intern", rec_data_dir=tmp_path) is True
    assert should_pause("eval-advocate-projects", rec_data_dir=tmp_path) is False


def test_R10_kill_global_makes_loop_exit(tmp_path):
    """`.kill` file makes `should_kill()` return True for everything."""
    from src.shutdown import should_kill

    (tmp_path / ".kill").touch()
    assert should_kill(rec_data_dir=tmp_path) is True
    assert should_kill("any-stage", rec_data_dir=tmp_path) is True


def test_R10_legacy_stop_treated_as_kill_alias(tmp_path):
    """The legacy `.stop` file is treated as a deprecated alias for `.kill`."""
    from src.shutdown import should_kill

    (tmp_path / ".stop").touch()
    assert should_kill(rec_data_dir=tmp_path) is True


# ============================================================================
# F-extra — Strict validation rejects bad model output
# Phase: P3 (F-extra)
# ============================================================================


def test_F_extra_missing_dimension_raises():
    """A model response missing an expected scoring dimension must raise,
    not silently fill with 5.0."""
    from src.agents.runner import _validate_agent_output, AgentOutputValidationError

    data = {"scores": {"dim1": 7.0}, "overall_score": 7.0}
    with pytest.raises(AgentOutputValidationError, match="missing required"):
        _validate_agent_output(data, candidate_id=1001,
                               expected_dims=["dim1", "dim2"])


def test_F_extra_unparseable_json_raises():
    """`parse_agent_response` must raise on JSON parse failure, not return {}."""
    from src.agents.runner import parse_agent_response, AgentOutputValidationError

    bad_response = "this is not json at all"
    agent_config = {"name": "test", "type": "scorer",
                    "scoring": {"dimensions": [{"name": "dim1"}]}}
    with pytest.raises(AgentOutputValidationError, match="Failed to parse JSON"):
        parse_agent_response(bad_response, agent_config, candidate_id=1001, blind=True)


# ============================================================================
# Existing-code tests (these should pass today, lock in current behavior)
# ============================================================================


def test_baseline_agents_needing_eval_returns_missing():
    """agents_needing_eval correctly returns agents with no provenance."""
    state = {"eval": {CREW: {"agents": {}}}}
    needed = agents_needing_eval(1001, ["a"], {"a": "h1"}, crew=CREW, state=state)
    assert needed == ["a"]


def test_baseline_agents_needing_eval_returns_stale():
    """agents_needing_eval returns agents whose stored config_hash differs
    from current_hashes."""
    state = {"eval": {CREW: {"agents": {"a": {"config_hash": "old", "overall_score": 5.0}}}}}
    needed = agents_needing_eval(1001, ["a"], {"a": "new"}, crew=CREW, state=state)
    assert needed == ["a"]


def test_baseline_agents_needing_eval_skips_done():
    """agents_needing_eval skips agents whose provenance is current."""
    state = {"eval": {CREW: {"agents": {"a": {"config_hash": "h1", "overall_score": 5.0}}}}}
    needed = agents_needing_eval(1001, ["a"], {"a": "h1"}, crew=CREW, state=state)
    assert needed == []
