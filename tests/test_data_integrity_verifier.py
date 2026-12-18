"""Deep coverage for `src/agents/data_integrity_verifier.py`
(plan 18 P7 / F8 / R2).

The verifier walks state.yaml `input_hash` pointers and reports drift
against the per-run object store. It NEVER auto-fixes — operator action
is always required.
"""

from __future__ import annotations

import json

import pytest

from src.agents.data_integrity_verifier import (
    DriftEntry,
    VerificationReport,
    verify_candidate,
    verify_all,
    write_report_log,
)
from src.eval_object_store import write_run_if_new


CREW = "v2-default"
CID = 1001


@pytest.fixture
def candidates_root(tmp_path, monkeypatch):
    """Patch CANDIDATES_BASE to a temp dir."""
    import src.candidate_paths as cp
    monkeypatch.setattr(cp, "CANDIDATES_BASE", tmp_path / "candidates")
    (tmp_path / "candidates" / str(CID)).mkdir(parents=True, exist_ok=True)
    return tmp_path / "candidates"


def _state(agents_prov: dict[str, dict] | None = None) -> dict:
    return {
        "txt": {"ok": True, "hash": "txtaaaaa"},
        "md": {"ok": True, "hash": "mdaaaaa"},
        "eval": {CREW: {"agents": agents_prov or {}}},
    }


# ---- happy path: pointer matches an existing file -------------------------


def test_no_drift_when_file_exists(candidates_root):
    """The pointer's input_hash file exists in the object store → no drift."""
    write_run_if_new(CID, CREW, "advocate-projects", "x1y2", "content")
    state = _state({"advocate-projects": {"input_hash": "x1y2"}})
    drifts = verify_candidate(CID, CREW, state=state)
    assert drifts == []


def test_no_drift_when_no_provenance(candidates_root):
    """Empty agents block → nothing to verify, no drift."""
    drifts = verify_candidate(CID, CREW, state=_state())
    assert drifts == []


def test_legacy_provenance_without_input_hash_skipped(candidates_root):
    """Pre-F1 entries (no input_hash field) aren't drift — they're
    backward-compat data and the verifier silently skips them."""
    state = _state({"advocate-projects": {"config_hash": "x", "overall_score": 7.5}})
    drifts = verify_candidate(CID, CREW, state=state)
    assert drifts == []


# ---- drift detection ------------------------------------------------------


def test_drift_when_pointer_has_no_file(candidates_root):
    """state.yaml says input_hash=x1y2 but no file at the path → drift."""
    state = _state({"advocate-projects": {"input_hash": "x1y2"}})
    drifts = verify_candidate(CID, CREW, state=state)
    assert len(drifts) == 1
    assert drifts[0].kind == "missing_file"
    assert drifts[0].agent == "advocate-projects"
    assert drifts[0].stored_input_hash == "x1y2"
    assert drifts[0].candidate_id == CID
    assert drifts[0].crew == CREW


def test_drift_for_multiple_agents(candidates_root):
    """Each agent with a missing file produces its own drift entry."""
    state = _state({
        "advocate-projects": {"input_hash": "x1y2"},
        "screener-quality": {"input_hash": "q3q4"},
        "detector-intern":  {"input_hash": "z1z2"},
    })
    drifts = verify_candidate(CID, CREW, state=state)
    assert len(drifts) == 3
    assert {d.agent for d in drifts} == {
        "advocate-projects", "screener-quality", "detector-intern"
    }


def test_drift_partial_some_present_some_missing(candidates_root):
    """Mix of present + missing files: only missing produces drift."""
    write_run_if_new(CID, CREW, "advocate-projects", "x1y2", "content")
    state = _state({
        "advocate-projects": {"input_hash": "x1y2"},  # exists
        "screener-quality":  {"input_hash": "q3q4"},  # missing
    })
    drifts = verify_candidate(CID, CREW, state=state)
    assert len(drifts) == 1
    assert drifts[0].agent == "screener-quality"


# ---- read-only guarantee --------------------------------------------------


def test_verifier_does_not_mutate_state(candidates_root):
    """The verifier accepts state by reference but must not modify it."""
    state = _state({"advocate-projects": {"input_hash": "x1y2"}})
    state_before = json.dumps(state, sort_keys=True)
    verify_candidate(CID, CREW, state=state)
    state_after = json.dumps(state, sort_keys=True)
    assert state_before == state_after


def test_verifier_does_not_create_object_files(candidates_root):
    """Verifier reports missing files but does NOT create them."""
    state = _state({"advocate-projects": {"input_hash": "x1y2"}})
    verify_candidate(CID, CREW, state=state)
    # The file is still missing — verifier reports, never auto-fixes
    from src.eval_object_store import is_run_done
    assert is_run_done(CID, CREW, "advocate-projects", "x1y2") is False


# ---- verify_all walks all candidates --------------------------------------


def test_verify_all_walks_all_candidates(candidates_root, tmp_path):
    """`verify_all` walks every candidate dir under CANDIDATES_BASE."""
    # Write state files for two candidates with drift
    import yaml as _yaml
    for cid in (1001, 2002):
        cdir = candidates_root / str(cid)
        cdir.mkdir(parents=True, exist_ok=True)
        sp = cdir / "state.yaml"
        sp.write_text(_yaml.dump(_state({
            "advocate-projects": {"input_hash": f"miss{cid}"}
        })))
    report = verify_all(CREW)
    assert report.candidates_scanned == 2
    assert report.candidates_with_drift == 2
    assert report.drift_count == 2


def test_verify_all_skips_non_int_dirs(candidates_root):
    """Directories whose name isn't an integer are ignored."""
    (candidates_root / "old-backup").mkdir()
    report = verify_all(CREW)
    assert report.candidates_scanned == 0


def test_verify_all_skips_dirs_without_state(candidates_root):
    """A candidate dir without state.yaml is silently skipped."""
    (candidates_root / "1001" / "profile.yaml").write_text("id: 1001\n")
    report = verify_all(CREW)
    assert report.candidates_scanned == 0


# ---- log writing ----------------------------------------------------------


def test_write_report_log_creates_file(tmp_path):
    """`write_report_log` produces a JSONL file with summary + entries."""
    report = VerificationReport()
    report.candidates_scanned = 5
    report.candidates_with_drift = 1
    report.drift_entries.append(DriftEntry(
        candidate_id=1001, crew=CREW, agent="advocate-projects",
        kind="missing_file", stored_input_hash="x1y2",
        note="testdata",
    ))
    log_path = tmp_path / "test.jsonl"
    write_report_log(report, log_path=log_path)
    assert log_path.exists()
    lines = log_path.read_text().strip().splitlines()
    # First line is the summary
    summary = json.loads(lines[0])
    assert summary["kind"] == "summary"
    assert summary["candidates_scanned"] == 5
    assert summary["drift_count"] == 1
    # Second line is the drift entry
    entry = json.loads(lines[1])
    assert entry["kind"] == "missing_file"
    assert entry["agent"] == "advocate-projects"
    assert entry["candidate_id"] == 1001


def test_write_report_log_appends(tmp_path):
    """Running twice appends rather than overwrites."""
    report = VerificationReport(candidates_scanned=1)
    log_path = tmp_path / "append.jsonl"
    write_report_log(report, log_path=log_path)
    write_report_log(report, log_path=log_path)
    lines = log_path.read_text().strip().splitlines()
    # 2 summary lines (one per call), no drift entries this time
    assert len(lines) == 2
