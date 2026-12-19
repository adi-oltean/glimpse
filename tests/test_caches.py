"""Tests for cache loading: state cache trust + spot-check verification.

Verify no data is lost during cache transitions.
"""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import msgpack
import yaml

from src.state_db import StateDB


def _make_db():
    db = StateDB()
    db._save_to_disk = lambda *a, **kw: None
    return db


def _setup_candidates(tmp_path, candidates):
    """Create candidate dirs with state.yaml files."""
    for cid, state in candidates.items():
        cdir = tmp_path / str(cid)
        cdir.mkdir()
        with open(cdir / "state.yaml", "w") as f:
            yaml.dump(state, f)


def _setup_cache(tmp_path, candidates):
    """Create msgpack state cache."""
    cache_path = tmp_path / ".state_cache.msgpack"
    data = {str(k): v for k, v in candidates.items()}
    with open(cache_path, "wb") as f:
        f.write(msgpack.packb(data, use_bin_type=True))


def _patch_dirs(tmp_path):
    """Context manager to patch config dirs."""
    import src.config as cfg
    from src import state_db as sdb_mod
    return {
        "cfg_cand": cfg.CANDIDATES_DIR,
        "cfg_data_dir": cfg.GLIMPSE_DATA_DIR,
        "sdb_rdd": sdb_mod.GLIMPSE_DATA_DIR,
    }


def _apply_patches(tmp_path, saved):
    import src.config as cfg
    from src import state_db as sdb_mod
    cfg.CANDIDATES_DIR = tmp_path
    cfg.GLIMPSE_DATA_DIR = tmp_path
    sdb_mod.GLIMPSE_DATA_DIR = tmp_path


def _restore_patches(saved):
    import src.config as cfg
    from src import state_db as sdb_mod
    cfg.CANDIDATES_DIR = saved["cfg_cand"]
    cfg.GLIMPSE_DATA_DIR = saved["cfg_data_dir"]
    sdb_mod.GLIMPSE_DATA_DIR = saved["sdb_rdd"]


# --- State Cache Tests ---

def test_cold_start_loads_yaml(tmp_path):
    """No cache: loads all state.yaml files, creates cache."""
    states = {
        100: {"txt": {"ok": True}, "index_hash": "aaa"},
        200: {"txt": {"ok": True}, "index_hash": "bbb"},
    }
    _setup_candidates(tmp_path, states)

    saved = _patch_dirs(tmp_path)
    _apply_patches(tmp_path, saved)
    try:
        db = StateDB()
        db._save_to_disk = lambda *a, **kw: None
        count = db.load()
        assert count == 2
        assert db.get(100)["txt"]["ok"] is True
        assert (tmp_path / ".state_cache.msgpack").exists()
    finally:
        _restore_patches(saved)


def test_warm_start_trusts_cache(tmp_path):
    """Cache exists: loaded directly, state.yaml only spot-checked."""
    states = {
        100: {"txt": {"ok": True}, "index_hash": "aaa"},
        200: {"screen": {"ok": True, "tier": "top"}, "index_hash": "bbb"},
    }
    _setup_candidates(tmp_path, states)
    _setup_cache(tmp_path, states)

    saved = _patch_dirs(tmp_path)
    _apply_patches(tmp_path, saved)
    try:
        db = StateDB()
        db._save_to_disk = lambda *a, **kw: None
        count = db.load()
        assert count == 2
        assert db.get(200).get("screen", {}).get("tier") == "top"
    finally:
        _restore_patches(saved)


def test_corrupt_cache_falls_back_to_yaml(tmp_path):
    """Corrupt cache: falls back to full YAML scan."""
    states = {100: {"txt": {"ok": True}, "index_hash": "aaa"}}
    _setup_candidates(tmp_path, states)

    # Write corrupt cache
    with open(tmp_path / ".state_cache.msgpack", "wb") as f:
        f.write(b"corrupt garbage data")

    saved = _patch_dirs(tmp_path)
    _apply_patches(tmp_path, saved)
    try:
        db = StateDB()
        db._save_to_disk = lambda *a, **kw: None
        count = db.load()
        assert count == 1
        assert db.get(100)["txt"]["ok"] is True
    finally:
        _restore_patches(saved)


def test_cache_mismatch_triggers_full_reload(tmp_path):
    """Cache with wrong hash triggers full YAML reload."""
    disk_state = {"txt": {"ok": True}, "index_hash": "disk_hash"}
    cache_state = {"txt": {"ok": True}, "index_hash": "wrong_hash"}

    _setup_candidates(tmp_path, {100: disk_state})
    _setup_cache(tmp_path, {100: cache_state})

    saved = _patch_dirs(tmp_path)
    _apply_patches(tmp_path, saved)
    try:
        db = StateDB()
        db._save_to_disk = lambda *a, **kw: None
        count = db.load()
        assert count == 1
        # Should have disk version (full reload triggered by mismatch)
        assert db.get(100)["index_hash"] == "disk_hash"
    finally:
        _restore_patches(saved)


def test_git_pull_doesnt_break_cache(tmp_path):
    """Simulates git pull changing mtimes — cache is still trusted."""
    states = {
        100: {"txt": {"ok": True}, "index_hash": "aaa"},
        200: {"txt": {"ok": True}, "index_hash": "bbb"},
    }
    _setup_candidates(tmp_path, states)
    _setup_cache(tmp_path, states)

    # Touch all state.yaml files (simulates git pull changing mtimes)
    import os
    import time
    future = time.time() + 100
    for cid in states:
        os.utime(tmp_path / str(cid) / "state.yaml", (future, future))

    saved = _patch_dirs(tmp_path)
    _apply_patches(tmp_path, saved)
    try:
        db = StateDB()
        db._save_to_disk = lambda *a, **kw: None
        count = db.load()
        # Should still load from cache (index_hash matches)
        assert count == 2
    finally:
        _restore_patches(saved)


# --- Scores Cache Tests ---

def test_scores_from_provenance(tmp_path):
    """Scores are read from state.yaml provenance, not scores.json."""
    from src.eval_reader import load_scores

    state = {
        "eval": {
            "v1-default": {
                "agents": {
                    "advocate-education": {
                        "scores": {"academic": 7.5, "depth": 6.0},
                        "overall_score": 6.75,
                    }
                }
            }
        }
    }
    result = load_scores(12345, crew="v1-default", state=state)
    assert result["advocate-education"]["academic"] == 7.5
    assert result["advocate-education"]["depth"] == 6.0


def test_scores_no_legacy_fallback(tmp_path):
    """Plan 18 P9: the legacy YAML scan fallback in load_scores was
    deleted. If provenance has no `scores` field, the result is empty.
    The agent must re-run to land scores in StateDB provenance.
    """
    from src.eval_reader import load_scores

    state = {
        "eval": {
            "v1-default": {
                "agents": {
                    "screener-fit": {
                        # Provenance entry exists, but no `scores` key
                        "output_path": "evaluations/v1-default/screener-fit_abcd1234.yaml",
                        "config_hash": "abcd1234",
                    }
                }
            }
        }
    }
    cdir = tmp_path / "candidates" / "12345"
    cdir.mkdir(parents=True)
    with patch("src.eval_reader._candidate_dir", return_value=cdir):
        result = load_scores(12345, crew="v1-default", state=state)
    # No scores in provenance + no fallback → empty
    assert result == {}
