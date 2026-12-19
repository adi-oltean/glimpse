"""Tests for StateDB in-memory state database."""

import tempfile
from pathlib import Path
from unittest.mock import patch

import yaml

from src.state_db import StateDB, STAGES


def _make_db():
    """Create a StateDB that won't write to real candidate dirs."""
    db = StateDB()
    db._save_to_disk = lambda *a, **kw: None  # no-op disk writes
    return db


def test_empty_db():
    db = _make_db()
    assert db.get(42) == {}
    assert db.global_stats()["total"] == 0


def test_update_and_get():
    db = _make_db()
    db.update(42, "txt", ok=True, hash="abc123")
    state = db.get(42)
    assert state["txt"]["ok"] is True
    assert state["txt"]["hash"] == "abc123"
    assert "at" in state["txt"]


def test_update_multiple_stages():
    db = _make_db()
    db.update(42, "txt", ok=True)
    db.update(42, "md", ok=True)
    db.update(42, "enrich", ok=False, reason="api_error")
    state = db.get(42)
    assert state["txt"]["ok"] is True
    assert state["md"]["ok"] is True
    assert state["enrich"]["ok"] is False


def test_global_stats():
    db = _make_db()
    db._loaded = True
    db.update(1, "txt", ok=True)
    db.update(2, "txt", ok=True)
    db.update(3, "txt", ok=False, reason="failed")
    gs = db.global_stats()
    assert gs["total"] == 3
    assert gs["stages"]["txt"]["ok"] == 2
    assert gs["stages"]["txt"]["fail"] == 1
    assert gs["stages"]["txt"]["unprocessed"] == 0
    # md: all 3 unprocessed (no downstream propagation, get_work handles filtering)
    assert gs["stages"]["md"]["unprocessed"] == 3


def test_stage_summary():
    db = _make_db()
    db._loaded = True
    db.update(1, "screen", **{"v2-default": {"ok": True, "tier": "top"}})
    db.update(2, "screen", **{"v2-default": {"ok": True, "tier": "average"}})
    summary = db.stage_summary("screen")
    assert summary["ok"] == 2
    assert summary["fail"] == 0


def test_candidates_by_stage_status():
    db = _make_db()
    db._loaded = True
    db.update(1, "txt", ok=True)
    db.update(2, "txt", ok=True)
    db.update(3, "txt", ok=False, reason="failed")
    ok_ids = db.candidates_by_stage_status("txt", "ok")
    assert 1 in ok_ids
    assert 2 in ok_ids
    fail_ids = db.candidates_by_stage_status("txt", "fail")
    assert 3 in fail_ids


def test_on_change_callback():
    db = _make_db()
    db._loaded = True
    events = []
    db.on_change(lambda cid, stage, state: events.append((cid, stage)))
    db.update(42, "txt", ok=True)
    assert len(events) == 1
    assert events[0] == (42, "txt")


def test_load_from_disk(monkeypatch):
    """Test loading state files from disk.

    Patches both `cfg.CANDIDATES_DIR` (so the YAML scan uses the temp
    dir) and `state_db.GLIMPSE_DATA_DIR` (so the .state_cache.msgpack lookup
    doesn't load the real production cache).
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        # Create fake candidate dirs with state files
        candidates_dir = tmp_path / "candidates"
        candidates_dir.mkdir()
        for cid in [100, 200, 300]:
            cdir = candidates_dir / str(cid)
            cdir.mkdir()
            state = {"txt": {"ok": True, "at": "2025-01-01T00:00:00Z"}}
            with open(cdir / "state.yaml", "w") as f:
                yaml.dump(state, f)

        import src.config as cfg
        import src.state_db as sd
        monkeypatch.setattr(cfg, "CANDIDATES_DIR", candidates_dir)
        monkeypatch.setattr(sd, "GLIMPSE_DATA_DIR", tmp_path)

        db = StateDB()
        count = db.load()
        assert count == 3
        assert db.get(100)["txt"]["ok"] is True
        assert db.global_stats()["total"] == 3


# --- Propagation tests ---

def test_screen_reject_blocks_eval_via_get_work():
    """Crew-aware: rejected screening tier excludes candidate from eval work."""
    db = _make_db()
    db.update(42, "txt", ok=True)
    db.update(42, "md", ok=True)
    db.update(42, "enrich", ok=True)
    db.update(42, "screen", ok=True, **{"v2-default": {"ok": True, "tier": "below_average"}})
    # Candidate should NOT appear in eval work for this crew
    work = db.get_work("eval", crew="v2-default")
    assert 42 not in work


def test_screen_accept_allows_eval_work():
    """Crew-aware: accepted screening tier allows candidate into eval work."""
    db = _make_db()
    db.update(42, "txt", ok=True)
    db.update(42, "md", ok=True)
    db.update(42, "enrich", ok=True)
    db.update(42, "screen", ok=True, **{"v2-default": {"ok": True, "tier": "above_average"}})
    work = db.get_work("eval", crew="v2-default")
    assert 42 in work


def test_txt_fail_excludes_from_downstream_work():
    """txt failure means candidate doesn't appear in md/enrich work queues."""
    db = _make_db()
    db.update(42, "txt", ok=False, reason="extraction_failed")
    assert 42 not in db.get_work("md")
    assert 42 not in db.get_work("enrich")
    # No blocked entries written to downstream stages
    state = db.get(42)
    assert "md" not in state
    assert "enrich" not in state


def test_no_source_excludes_from_downstream_work():
    """txt no_source means candidate doesn't appear in downstream work."""
    db = _make_db()
    db.update(42, "txt", ok=False, reason="no_source")
    assert 42 not in db.get_work("md")
    assert "md" not in db.get(42)


def test_backoff_excludes_from_work():
    """Backed-off candidates don't appear in work queues."""
    db = _make_db()
    db.update(42, "txt", ok=True)
    assert 42 in db.get_work("md")
    db.backoff([42], duration_seconds=60)
    assert 42 not in db.get_work("md")
    db.release_backoff([42])
    assert 42 in db.get_work("md")


def test_recompute_global_categories():
    """_recompute_global uses all 6 categories, no 'pending'.
    For crew-aware stages (eval), ok lives in crew sub-dicts."""
    db = _make_db()
    # Per-crew ok for eval (not top-level)
    db.update(1, "eval", **{"v2-default": {"ok": True, "score": 7.5}})
    db.update(2, "eval", ok=False, reason="ineligible")
    db.update(3, "eval", ok=False, reason="blocked")
    db.update(4, "eval", ok=False, reason="no_source")
    db.update(5, "eval", ok=False, reason="error")
    # candidate 6 has no eval entry → unprocessed
    db._candidates[6] = {}
    db._recompute_global()
    s = db._global["eval"]
    assert s["ok"] == 1
    assert s["ineligible"] == 1
    assert s["blocked"] == 1
    assert s["no_source"] == 1
    assert s["fail"] == 1
    assert s["unprocessed"] == 1
    assert "pending" not in s


def test_get_status_eligible_count():
    """get_status shows eval counts (per-crew ok)."""
    db = _make_db()
    db.update(1, "screen", **{"v2-default": {"ok": True, "tier": "above_average"}})
    db.update(1, "eval", **{"v2-default": {"ok": True, "score": 7.5}})
    db.update(2, "screen", **{"v2-default": {"ok": True, "tier": "average"}})
    db.update(3, "screen", **{"v2-default": {"ok": True, "tier": "average"}})
    # candidate 3 has no eval yet → unprocessed
    status = db.get_status()
    eval_status = status["stages"]["eval"]
    assert eval_status["done"] == 1


def test_no_downstream_propagation():
    """Failed stages do NOT write blocked state to downstream stages."""
    db = _make_db()
    db.update(1, "txt", ok=False, reason="no_source")
    state = db.get(1)
    # md depends on txt, but should NOT have a blocked entry
    assert "md" not in state or state.get("md", {}).get("reason") != "blocked"
