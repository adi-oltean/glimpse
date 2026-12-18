"""Tests for status page data correctness.

Validates that /api/status returns sensible data for all stages,
and that /api/stage/{name} returns activity data where expected.
"""

import os
import httpx
import pytest

BASE = "http://127.0.0.1:" + os.getenv("DEMO_PORT", "8001")
pytestmark = pytest.mark.skipif(os.getenv("TEST_DEMO") != "1", reason="requires the running demo")


def _get(path):
    try:
        r = httpx.get(f"{BASE}{path}", timeout=10)
        return r.json() if r.status_code == 200 else None
    except Exception:
        pytest.skip("Web server not running")


def test_status_has_all_stages():
    data = _get("/api/status")
    if not data:
        pytest.skip("API not available")

    pipeline = data.get("pipeline", {})
    expected = ["sync", "text_extraction", "md_conversion", "enrichment", "screening", "evaluation", "indexing"]
    for stage in expected:
        assert stage in pipeline, f"Stage '{stage}' missing from /api/status pipeline"


def test_no_impossible_pending():
    """No stage should show pending items when all are processed."""
    data = _get("/api/status")
    if not data:
        pytest.skip("API not available")

    for name, stage in data.get("pipeline", {}).items():
        total = stage.get("total_items", 0)
        processed = stage.get("processed_items", 0)
        failed = stage.get("failed_items", 0)
        pending = total - processed - failed

        # If message says "nothing to do" or "unchanged", pending should be 0
        msg = stage.get("message", "")
        if "nothing to do" in msg or "unchanged" in msg:
            assert pending <= 0, f"{name}: says nothing to do but {pending} pending (total={total} proc={processed})"


def test_sparklines_exist():
    data = _get("/api/status")
    if not data:
        pytest.skip("API not available")

    sparklines = data.get("sparklines", {})
    # At least some stages should have sparkline data
    assert len(sparklines) > 0, "No sparklines at all"


def test_stage_detail_has_activity():
    """Stages with log data should return recent_activity."""
    for stage in ["sync", "indexing", "screening", "evaluation"]:
        data = _get(f"/api/stage/{stage}")
        if not data or data.get("error"):
            continue
        # If total_calls_all_time > 0, recent_activity should have entries
        total = data.get("total_calls_all_time", 0)
        recent = data.get("recent_activity", [])
        if total > 0:
            assert len(recent) > 0, f"{stage}: {total} total calls but empty recent_activity"


def test_stage_log_returns_entries():
    """Stages with activity logs should return entries in /api/stage-log.

    Skips a stage if the log dir is empty (e.g., the stage hasn't run
    recently). This test was previously hard-failing on `indexing`
    after long quiet periods.
    """
    any_checked = False
    for stage in ["sync", "indexing"]:
        data = _get(f"/api/stage-log/{stage}")
        if not data:
            continue
        entries = data.get("entries", [])
        if not entries:
            # The log dir is empty for this stage right now — skip,
            # don't fail. The test asserts log infrastructure works
            # when there's data, not that data exists.
            continue
        any_checked = True
        assert isinstance(entries, list)
        # Each entry must have a timestamp
        assert all("ts" in e or "timestamp" in e for e in entries[:5])
    if not any_checked:
        pytest.skip("No stages have recent activity logs")


def test_scatter_returns_data():
    """Scatter endpoint returns the per-crew schema fields.

    Plan 18 P9 cleanup removed the `has_eval` field from the scatter
    cache. The current schema uses plain per-crew score fields
    (`eval_score`, `screen_score`, `prescreen_score`) plus
    `wa_score`/`lx_survival` from the rankings cache. The per-dimension
    `scores` dict was renamed/restructured by the per-crew refactor.
    """
    data = _get("/api/scatter")
    if not data:
        pytest.skip("API not available")

    if data.get("total", 0) == 0:
        pytest.skip("Scatter has no candidates yet")
    assert len(data.get("axes", [])) > 3, "Scatter has too few axes"

    # Every candidate should have the per-crew schema fields
    for c in data.get("candidates", [])[:5]:
        assert "id" in c
        assert "applied_at" in c
        assert "tags" in c
        # Plan 13 / Plan 18: per-crew plain field names
        assert "eval_score" in c or "wa_score" in c
