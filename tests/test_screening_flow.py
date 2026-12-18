"""Test screening flow: pre-screen → screen → eval gating."""

from src.state_db import StateDB, STAGES, STAGE_DEPS, REJECT_TIERS


def _make_db():
    db = StateDB()
    db._loaded = True
    return db


def test_prescreen_depends_on_enrich():
    """pre-screen requires enrich to be ok."""
    assert "enrich" in STAGE_DEPS["pre-screen"]


def test_screen_depends_on_prescreen():
    """screen requires pre-screen to be ok."""
    assert "pre-screen" in STAGE_DEPS["screen"]


def test_eval_depends_on_screen_and_md():
    """eval requires screen + md."""
    assert "screen" in STAGE_DEPS["eval"]
    assert "md" in STAGE_DEPS["eval"]


def test_prescreen_pass_enables_screen():
    """Candidate passing pre-screen appears in screen work queue."""
    db = _make_db()
    db.update(1, "txt", ok=True)
    db.update(1, "enrich", ok=True)
    db.update(1, "pre-screen", ok=True, **{"v2-default": {"ok": True, "tier": "above_average"}})
    work = db.get_work("screen", crew="v2-default")
    assert 1 in work


def test_prescreen_reject_blocks_screen():
    """Candidate rejected in pre-screen does NOT appear in screen work queue."""
    db = _make_db()
    db.update(1, "txt", ok=True)
    db.update(1, "enrich", ok=True)
    db.update(1, "pre-screen", ok=True, **{"v2-default": {"ok": True, "tier": "flagged"}})
    work = db.get_work("screen", crew="v2-default")
    assert 1 not in work


def test_screen_pass_enables_eval():
    """Candidate passing screen appears in eval work queue."""
    db = _make_db()
    db.update(1, "txt", ok=True)
    db.update(1, "md", ok=True)
    db.update(1, "enrich", ok=True)
    db.update(1, "pre-screen", ok=True, **{"v2-default": {"ok": True, "tier": "above_average"}})
    db.update(1, "screen", ok=True, **{"v2-default": {"ok": True, "tier": "average"}})
    work = db.get_work("eval", crew="v2-default")
    assert 1 in work


def test_screen_reject_blocks_eval():
    """Candidate rejected in screen does NOT appear in eval work queue."""
    db = _make_db()
    db.update(1, "txt", ok=True)
    db.update(1, "md", ok=True)
    db.update(1, "enrich", ok=True)
    db.update(1, "pre-screen", ok=True, **{"v2-default": {"ok": True, "tier": "above_average"}})
    db.update(1, "screen", ok=True, **{"v2-default": {"ok": True, "tier": "below_average"}})
    work = db.get_work("eval", crew="v2-default")
    assert 1 not in work


def test_no_blocked_entries_written():
    """Failed stages do NOT write blocked entries to downstream stages."""
    db = _make_db()
    db.update(1, "txt", ok=False, reason="extraction_failed")
    state = db.get(1)
    # Only txt should have state, no downstream pollution
    assert "md" not in state
    assert "enrich" not in state
    assert "pre-screen" not in state


def test_missing_prereq_excludes_from_work():
    """Candidate without enrich done doesn't appear in pre-screen work."""
    db = _make_db()
    db.update(1, "txt", ok=True)
    # enrich NOT done
    work = db.get_work("pre-screen", crew="v2-default")
    assert 1 not in work
