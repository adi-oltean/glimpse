"""Deep coverage for `src/eval_object_store.py` (plan 18 P2 / F2).

Verifies:
- Path layout (per agent, per composite)
- Existence checks
- Write-with-lock semantics: first writer writes, second discards
- Atomic write-then-rename (no truncated files on crash mid-write)
- Multiple input_hashes coexist for the same agent (R5)
- Different agents land in disjoint directories (R9)
- History listing returns all runs in directory order
"""

from __future__ import annotations

import os
import threading

import pytest

from src.eval_object_store import (
    agent_run_path,
    composite_run_path,
    is_run_done,
    is_composite_done,
    write_run_with_lock,
    write_run_if_new,
    write_composite_if_new,
    list_runs_for_agent,
    list_runs_for_composite,
)


CREW = "v2-default"
CID = 1001


@pytest.fixture
def candidates_root(tmp_path, monkeypatch):
    """Patch CANDIDATES_BASE so the object store uses a temp dir."""
    import src.candidate_paths as cp
    monkeypatch.setattr(cp, "CANDIDATES_BASE", tmp_path / "candidates")
    return tmp_path / "candidates"


# ---- path layout -----------------------------------------------------------


def test_agent_run_path_layout(candidates_root):
    p = agent_run_path(CID, CREW, "advocate-projects", "x1y2")
    assert str(p).endswith("candidates/1001/evaluations/v2-default/advocate-projects/x1y2.yaml")


def test_composite_run_path_layout(candidates_root):
    p = composite_run_path(CID, CREW, "abc12345")
    assert str(p).endswith("candidates/1001/evaluations/v2-default/composite/abc12345.yaml")


def test_path_for_different_agents_is_disjoint(candidates_root):
    """R9: two workers writing different agents touch different files."""
    p1 = agent_run_path(CID, CREW, "advocate-projects", "x1y2")
    p2 = agent_run_path(CID, CREW, "screener-quality", "x1y2")
    assert p1 != p2
    assert p1.parent != p2.parent


def test_path_for_different_input_hash_same_agent(candidates_root):
    """R5: multiple input_hashes coexist as siblings."""
    p1 = agent_run_path(CID, CREW, "advocate-projects", "x1y2")
    p2 = agent_run_path(CID, CREW, "advocate-projects", "x1y3")
    assert p1.parent == p2.parent
    assert p1.name != p2.name


# ---- existence checks ------------------------------------------------------


def test_is_run_done_false_when_missing(candidates_root):
    assert is_run_done(CID, CREW, "advocate-projects", "x1y2") is False


def test_is_run_done_true_after_write(candidates_root):
    write_run_if_new(CID, CREW, "advocate-projects", "x1y2", "content")
    assert is_run_done(CID, CREW, "advocate-projects", "x1y2") is True


def test_is_composite_done_false_when_missing(candidates_root):
    assert is_composite_done(CID, CREW, "abc12345") is False


def test_is_composite_done_true_after_write(candidates_root):
    write_composite_if_new(CID, CREW, "abc12345", "content")
    assert is_composite_done(CID, CREW, "abc12345") is True


# ---- write-with-lock semantics ---------------------------------------------


def test_first_write_succeeds(candidates_root):
    ok = write_run_if_new(CID, CREW, "advocate-projects", "x1y2", "first")
    assert ok is True
    p = agent_run_path(CID, CREW, "advocate-projects", "x1y2")
    assert p.exists()
    assert p.read_text() == "first"


def test_second_write_discards(candidates_root):
    """R8: second writer to the same path sees file exists and discards."""
    ok1 = write_run_if_new(CID, CREW, "advocate-projects", "x1y2", "first")
    ok2 = write_run_if_new(CID, CREW, "advocate-projects", "x1y2", "second")
    assert ok1 is True
    assert ok2 is False
    p = agent_run_path(CID, CREW, "advocate-projects", "x1y2")
    assert p.read_text() == "first"  # not overwritten


def test_concurrent_writers_serialize(candidates_root):
    """Two threads writing the same path: exactly one wins, the other
    discards. The winning content is intact."""
    p = agent_run_path(CID, CREW, "advocate-projects", "x1y2")
    results: list[bool] = []
    barrier = threading.Barrier(2)

    def writer(content: str) -> None:
        barrier.wait()  # try to maximize the race
        results.append(write_run_with_lock(p, content))

    t1 = threading.Thread(target=writer, args=("alpha",))
    t2 = threading.Thread(target=writer, args=("beta",))
    t1.start(); t2.start()
    t1.join(); t2.join()

    # Exactly one True, one False
    assert sorted(results) == [False, True]
    assert p.exists()
    # The winning content is one of the two strings, intact
    assert p.read_text() in ("alpha", "beta")


def test_atomic_write_no_intermediate_state(candidates_root):
    """The write-then-rename ensures readers never see a partial file."""
    p = agent_run_path(CID, CREW, "advocate-projects", "x1y2")
    write_run_if_new(CID, CREW, "advocate-projects", "x1y2", "complete content")
    # No .tmp file left around
    tmp = p.with_suffix(p.suffix + ".tmp")
    assert not tmp.exists()
    assert p.exists()


def test_lock_file_persists_after_write(candidates_root):
    """The .lock sibling file is created and persists; harmless to keep."""
    write_run_if_new(CID, CREW, "advocate-projects", "x1y2", "content")
    p = agent_run_path(CID, CREW, "advocate-projects", "x1y2")
    lock = p.with_suffix(p.suffix + ".lock")
    assert lock.exists()


def test_lock_file_excluded_from_history_listing(candidates_root):
    """`list_runs_for_agent` returns only .yaml files, not .lock files."""
    write_run_if_new(CID, CREW, "advocate-projects", "x1y2", "content")
    history = list_runs_for_agent(CID, CREW, "advocate-projects")
    assert len(history) == 1
    assert history[0].name == "x1y2.yaml"


# ---- history listing -------------------------------------------------------


def test_list_runs_returns_empty_for_unknown_agent(candidates_root):
    assert list_runs_for_agent(CID, CREW, "nonexistent") == []


def test_list_runs_returns_all_input_hashes(candidates_root):
    """R5: directory listing IS the history."""
    write_run_if_new(CID, CREW, "advocate-projects", "x1y2", "first")
    write_run_if_new(CID, CREW, "advocate-projects", "x1y3", "second")
    write_run_if_new(CID, CREW, "advocate-projects", "x1y4", "third")
    history = list_runs_for_agent(CID, CREW, "advocate-projects")
    names = {p.name for p in history}
    assert names == {"x1y2.yaml", "x1y3.yaml", "x1y4.yaml"}


def test_list_composite_returns_all_versions(candidates_root):
    write_composite_if_new(CID, CREW, "abc11111", "first composite")
    write_composite_if_new(CID, CREW, "def22222", "second composite")
    history = list_runs_for_composite(CID, CREW)
    names = {p.name for p in history}
    assert names == {"abc11111.yaml", "def22222.yaml"}


def test_history_isolated_per_candidate(candidates_root):
    """Two different candidates have separate object stores."""
    write_run_if_new(1001, CREW, "advocate-projects", "x1y2", "cand 1001")
    write_run_if_new(2002, CREW, "advocate-projects", "x1y2", "cand 2002")

    h1 = list_runs_for_agent(1001, CREW, "advocate-projects")
    h2 = list_runs_for_agent(2002, CREW, "advocate-projects")
    assert len(h1) == 1
    assert len(h2) == 1
    assert h1[0].read_text() == "cand 1001"
    assert h2[0].read_text() == "cand 2002"


def test_history_isolated_per_crew(candidates_root):
    """Two different crews have separate object stores for the same candidate."""
    write_run_if_new(CID, "v1-default", "advocate-projects", "x1y2", "v1 content")
    write_run_if_new(CID, "v2-default", "advocate-projects", "x1y2", "v2 content")

    h1 = list_runs_for_agent(CID, "v1-default", "advocate-projects")
    h2 = list_runs_for_agent(CID, "v2-default", "advocate-projects")
    assert h1[0].read_text() == "v1 content"
    assert h2[0].read_text() == "v2 content"
    assert h1[0] != h2[0]
