"""Deep coverage for `should_kill` / `should_pause` and the four
control file variants from plan 18 P6 / F7 / R10.

Verifies all four control files (.pause, .pause.{stage}, .kill, .kill.{stage})
plus the legacy `.stop` deprecation alias and hierarchical eval-stage
fallbacks.
"""

from __future__ import annotations

import pytest

from src.shutdown import should_kill, should_pause, should_stop


# ---- .pause global ---------------------------------------------------------


def test_pause_global_returns_true(tmp_path):
    (tmp_path / ".pause").touch()
    assert should_pause(rec_data_dir=tmp_path) is True
    assert should_pause("any-stage", rec_data_dir=tmp_path) is True


def test_pause_global_does_not_trigger_kill(tmp_path):
    (tmp_path / ".pause").touch()
    assert should_kill(rec_data_dir=tmp_path) is False


def test_no_files_means_neither(tmp_path):
    assert should_pause(rec_data_dir=tmp_path) is False
    assert should_kill(rec_data_dir=tmp_path) is False


# ---- .pause per-stage ------------------------------------------------------


def test_pause_per_stage_only_targeted(tmp_path):
    (tmp_path / ".pause.eval-detector-intern").touch()
    assert should_pause("eval-detector-intern", rec_data_dir=tmp_path) is True
    assert should_pause("eval-advocate-projects", rec_data_dir=tmp_path) is False
    assert should_pause("indexing", rec_data_dir=tmp_path) is False


def test_pause_per_stage_does_not_trigger_kill(tmp_path):
    (tmp_path / ".pause.indexing").touch()
    assert should_kill("indexing", rec_data_dir=tmp_path) is False


def test_pause_global_overrides_no_per_stage(tmp_path):
    """A global .pause makes EVERY stage pause regardless of per-stage."""
    (tmp_path / ".pause").touch()
    for stage in ["indexing", "ranking", "eval-detector-intern"]:
        assert should_pause(stage, rec_data_dir=tmp_path) is True


def test_pause_eval_worker_inherits_parent(tmp_path):
    """A worker like eval-detector-intern-w0 honors .pause.eval-detector-intern."""
    (tmp_path / ".pause.eval-detector-intern").touch()
    assert should_pause("eval-detector-intern-w0", rec_data_dir=tmp_path) is True
    assert should_pause("eval-detector-intern-w1", rec_data_dir=tmp_path) is True


def test_pause_evaluation_umbrella(tmp_path):
    """A `.pause.evaluation` file pauses all eval-* stages."""
    (tmp_path / ".pause.evaluation").touch()
    assert should_pause("eval-detector-intern", rec_data_dir=tmp_path) is True
    assert should_pause("eval-advocate-projects", rec_data_dir=tmp_path) is True
    # Non-eval stages are unaffected
    assert should_pause("indexing", rec_data_dir=tmp_path) is False


# ---- .kill global ----------------------------------------------------------


def test_kill_global_returns_true(tmp_path):
    (tmp_path / ".kill").touch()
    assert should_kill(rec_data_dir=tmp_path) is True
    assert should_kill("any-stage", rec_data_dir=tmp_path) is True


def test_kill_global_does_not_trigger_pause(tmp_path):
    """A kill is not a pause — should_pause stays False so the loop
    doesn't sleep before exit-checking."""
    (tmp_path / ".kill").touch()
    assert should_pause(rec_data_dir=tmp_path) is False


# ---- .kill per-stage -------------------------------------------------------


def test_kill_per_stage_only_targeted(tmp_path):
    (tmp_path / ".kill.indexing").touch()
    assert should_kill("indexing", rec_data_dir=tmp_path) is True
    assert should_kill("ranking", rec_data_dir=tmp_path) is False


def test_kill_eval_worker_inherits_parent(tmp_path):
    (tmp_path / ".kill.eval-detector-intern").touch()
    assert should_kill("eval-detector-intern-w0", rec_data_dir=tmp_path) is True


def test_kill_evaluation_umbrella(tmp_path):
    (tmp_path / ".kill.evaluation").touch()
    assert should_kill("eval-detector-intern", rec_data_dir=tmp_path) is True
    assert should_kill("eval-advocate-projects", rec_data_dir=tmp_path) is True
    assert should_kill("indexing", rec_data_dir=tmp_path) is False


# ---- legacy .stop alias ----------------------------------------------------


def test_legacy_stop_global_aliased_to_kill(tmp_path):
    (tmp_path / ".stop").touch()
    assert should_kill(rec_data_dir=tmp_path) is True
    # Backward compat shim
    assert should_stop() in (True, False)  # call shape still works


def test_legacy_stop_per_stage_aliased_to_kill(tmp_path):
    (tmp_path / ".stop.indexing").touch()
    assert should_kill("indexing", rec_data_dir=tmp_path) is True
    assert should_kill("ranking", rec_data_dir=tmp_path) is False


def test_legacy_stop_does_not_trigger_pause(tmp_path):
    (tmp_path / ".stop").touch()
    assert should_pause(rec_data_dir=tmp_path) is False


# ---- both pause and kill ---------------------------------------------------


def test_both_kill_and_pause_kill_wins_logically(tmp_path):
    """Both flags set: should_kill returns True, should_pause returns
    True. The pipeline loop checks should_kill first so kill wins."""
    (tmp_path / ".kill").touch()
    (tmp_path / ".pause").touch()
    assert should_kill(rec_data_dir=tmp_path) is True
    assert should_pause(rec_data_dir=tmp_path) is True


# ---- request_* helpers -----------------------------------------------------


def test_request_kill_creates_file(tmp_path, monkeypatch):
    """`request_kill` writes the .kill file."""
    import src.shutdown as sd
    monkeypatch.setattr(sd, "REC_DATA_DIR", tmp_path)
    monkeypatch.setattr(sd, "KILL_FILE", tmp_path / ".kill")
    sd.request_kill(reason="test")
    assert (tmp_path / ".kill").exists()


def test_request_pause_creates_file(tmp_path, monkeypatch):
    import src.shutdown as sd
    monkeypatch.setattr(sd, "REC_DATA_DIR", tmp_path)
    monkeypatch.setattr(sd, "PAUSE_FILE", tmp_path / ".pause")
    sd.request_pause(reason="test")
    assert (tmp_path / ".pause").exists()
