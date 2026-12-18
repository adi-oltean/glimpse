"""Tests for work allocation in StateDB.

Verifies that allocate_work hands out non-overlapping batches,
deallocate frees them, and done candidates are excluded.
"""

from src.state_db import StateDB


def _make_db():
    db = StateDB()
    db._save_to_disk = lambda *a, **kw: None
    return db


def _seed_candidates(db, n=20):
    """Seed candidates with screen+md done so they're ready for eval."""
    for i in range(n):
        cid = 1000 + i
        db._candidates[cid] = {
            "screen": {"ok": True, "tier": "average"},
            "md": {"ok": True},
            "txt": {"ok": True},
        }
    db._recompute_global()


def test_allocate_returns_candidates():
    db = _make_db()
    _seed_candidates(db, 10)
    batch = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(batch) == 5


def test_allocate_no_overlap():
    """Two allocations from different stages get different candidates."""
    db = _make_db()
    _seed_candidates(db, 10)
    batch1 = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    batch2 = db.allocate_work("eval-agent-b", limit=5, work_stage="eval")
    assert len(batch1) == 5
    assert len(batch2) == 5
    assert not set(batch1) & set(batch2), "batches should not overlap"


def test_allocate_same_stage_no_overlap():
    """Two workers on same stage get different candidates."""
    db = _make_db()
    _seed_candidates(db, 10)
    batch1 = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    batch2 = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(batch1) == 5
    assert len(batch2) == 5
    assert not set(batch1) & set(batch2)


def test_allocate_exhaustion():
    """When all candidates are allocated, returns empty."""
    db = _make_db()
    _seed_candidates(db, 5)
    batch1 = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(batch1) == 5
    batch2 = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(batch2) == 0


def test_deallocate_frees_candidates():
    """After deallocation, candidates can be re-allocated."""
    db = _make_db()
    _seed_candidates(db, 5)
    batch = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(batch) == 5

    # All allocated, nothing left
    empty = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(empty) == 0

    # Deallocate
    db.deallocate_work("eval-agent-a", batch[:3])

    # 3 freed, can re-allocate
    refilled = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(refilled) == 3
    assert set(refilled) == set(batch[:3])


def test_done_candidates_excluded():
    """Candidates marked done via update() are excluded from allocation."""
    db = _make_db()
    _seed_candidates(db, 5)
    batch = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(batch) == 5

    # Mark first 2 as done
    db.update(batch[0], "eval", ok=True)
    db.update(batch[1], "eval", ok=True)

    # Deallocate all
    db.deallocate_work("eval-agent-a", batch)

    # Only 3 should be available (2 are done)
    batch2 = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(batch2) == 3
    assert batch[0] not in batch2
    assert batch[1] not in batch2


def test_model_refused_excluded_from_screen_work():
    """Plan 21: candidates with screen.{crew}.reason=model_refused must
    not be returned by get_work() — refusal is deterministic, retrying
    burns money."""
    db = _make_db()
    for i in range(4):
        cid = 1000 + i
        db._candidates[cid] = {
            "txt": {"ok": True},
            "md": {"ok": True},
            "enrich": {"ok": True},
            "pre-screen": {"v2-default": {"ok": True, "tier": "top"}},
        }
    # Mark cid=1000 as model_refused; the rest are eligible.
    db._candidates[1000]["screen"] = {
        "v2-default": {"ok": False, "reason": "model_refused",
                       "refused_by": ["claude-opus-4-20250514",
                                      "claude-sonnet-4-20250514"]}
    }
    db._recompute_global()
    work = db.get_work("screen", crew="v2-default")
    assert 1000 not in work, "model_refused candidate must be skipped"
    assert sorted(work) == [1001, 1002, 1003]


def test_model_refused_excluded_from_eval_work():
    """Same policy on eval stage."""
    db = _make_db()
    for i in range(3):
        cid = 2000 + i
        db._candidates[cid] = {
            "txt": {"ok": True},
            "md": {"ok": True},
            "screen": {"v2-default": {"ok": True, "tier": "top"}},
        }
    db._candidates[2000]["eval"] = {
        "v2-default": {"ok": False, "reason": "model_refused"}
    }
    db._recompute_global()
    work = db.get_work("eval", crew="v2-default")
    assert 2000 not in work
    assert sorted(work) == [2001, 2002]


def test_rejected_tiers_excluded():
    """Candidates with rejected tiers are excluded from eval work (per-crew)."""
    db = _make_db()
    for i in range(5):
        cid = 1000 + i
        tier = "below_average" if i < 2 else "average"
        db._candidates[cid] = {
            "screen": {"v2-default": {"ok": True, "tier": tier}},
            "md": {"ok": True},
            "txt": {"ok": True},
        }
    db._recompute_global()

    batch = db.allocate_work("eval-agent-a", limit=10, work_stage="eval", crew="v2-default")
    assert len(batch) == 3  # 2 rejected, 3 eligible


def test_cross_stage_allocation():
    """Multiple agent stages allocate independently but don't overlap."""
    db = _make_db()
    _seed_candidates(db, 20)

    a = db.allocate_work("eval-advocate-education", limit=5, work_stage="eval")
    b = db.allocate_work("eval-screener-fit", limit=5, work_stage="eval")
    c = db.allocate_work("eval-advocate-projects", limit=5, work_stage="eval")

    assert len(a) == 5
    assert len(b) == 5
    assert len(c) == 5
    all_ids = set(a) | set(b) | set(c)
    assert len(all_ids) == 15  # no overlap


def test_work_stage_parameter():
    """work_stage defaults to stage if not provided."""
    db = _make_db()
    _seed_candidates(db, 5)
    # Without work_stage, uses stage name for get_work — "eval-agent-a" has no deps, returns nothing
    batch = db.allocate_work("eval-agent-a", limit=5)
    # "eval-agent-a" is not in STAGE_DEPS, so get_work treats it as no deps
    # All candidates qualify since they have no "eval-agent-a" stage data
    assert len(batch) == 5


# --- TTL expiry tests ---

def test_stale_allocations_expire():
    """Allocations older than TTL get expired."""
    import time as _time
    db = _make_db()
    _seed_candidates(db, 10)
    batch = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(batch) == 5

    # Simulate time passing by backdating the timestamps
    for cid in batch:
        db._allocated["eval-agent-a"][cid] = _time.time() - 400  # 400s ago, TTL is 300s

    expired = db.expire_stale_allocations()
    assert "eval-agent-a" in expired
    assert set(expired["eval-agent-a"]) == set(batch)

    # Candidates are now available again
    batch2 = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(batch2) == 5
    assert set(batch2) == set(batch)


def test_fresh_allocations_survive():
    """Allocations within TTL are not expired."""
    db = _make_db()
    _seed_candidates(db, 5)
    batch = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(batch) == 5

    expired = db.expire_stale_allocations()
    assert not expired  # nothing expired

    # Still allocated — can't re-allocate
    batch2 = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")
    assert len(batch2) == 0


def test_expected_crew_hash_invalidates_stale_ok():
    """Plan 18 P9 follow-up: when the caller passes an `expected_crew_hash`,
    a candidate's cached `eval.{crew}.ok` is treated as fresh ONLY if its
    stored crew_hash matches. Otherwise the candidate is queued for work.

    This ensures that adding a new agent (e.g., a new aggregator) to a crew
    automatically discovers work for already-finalized candidates without
    requiring an external migration script.
    """
    db = _make_db()
    # Seed two candidates: same screen state, both eval-finished but with
    # different stored crew_hash values.
    db._candidates[1001] = {
        "screen": {"v2-default": {"ok": True, "tier": "average"}},
        "md": {"ok": True},
        "txt": {"ok": True},
        "eval": {"v2-default": {"ok": True, "crew_hash": "old11111"}},
    }
    db._candidates[1002] = {
        "screen": {"v2-default": {"ok": True, "tier": "average"}},
        "md": {"ok": True},
        "txt": {"ok": True},
        "eval": {"v2-default": {"ok": True, "crew_hash": "new22222"}},
    }
    db._recompute_global()

    # Without expected_crew_hash, both are skipped on the cached ok flag
    no_hash = db.get_work("eval", crew="v2-default")
    assert 1001 not in no_hash
    assert 1002 not in no_hash

    # With expected_crew_hash="new22222", only 1001 (stale) is queued
    fresh = db.get_work(
        "eval", crew="v2-default", expected_crew_hash="new22222",
    )
    assert 1001 in fresh
    assert 1002 not in fresh

    # And via allocate_work, the same logic applies
    alloc = db.allocate_work(
        "eval-new-agent", work_stage="eval", crew="v2-default",
        expected_crew_hash="new22222",
    )
    assert 1001 in alloc
    assert 1002 not in alloc


def test_expected_crew_hash_does_not_falsely_skip_when_only_l1_done():
    """Plan 18 P9 follow-up regression: when an L1 agent runs on a
    legacy candidate, it must NOT stamp `crew_hash` on the eval block.
    Only the primary aggregator is allowed to write `crew_hash`,
    because the pair (`ok=True`, `crew_hash=current`) is the
    unforgeable claim "this candidate is fully evaluated by the
    current crew".

    Concrete failure being prevented: a candidate has stale
    `eval.{crew}.ok=True` from the legacy composite stage. The new
    pipeline runs detector-intern on it; if detector-intern stamps
    `crew_hash`, the next `allocate_work(expected_crew_hash=current)`
    sees a fresh-looking `ok=True + crew_hash=current` and skips the
    candidate, locking the aggregator out forever — same shape as the
    original ghost-ok bug we're trying to fix.
    """
    db = _make_db()
    # Set up the candidate exactly as production produced it: legacy
    # ok=True from the old composite, but a new agent (detector-intern)
    # has just run and (under the BUG) stamped current crew_hash.
    db._candidates[3001] = {
        "screen": {"v2-default": {"ok": True, "tier": "average"}},
        "md": {"ok": True},
        "txt": {"ok": True},
        "eval": {
            "v2-default": {
                "ok": True,
                "crew_hash": "current1",
                "agents": {
                    # detector-intern has provenance but the
                    # aggregator hasn't run on this candidate yet
                    "detector-intern": {
                        "config_hash": "abc",
                        "input_hash": "in_d",
                        "detected": False,
                    },
                    # No composite-weighted-mean entry
                },
            }
        },
    }
    db._recompute_global()

    # The bug: passing expected_crew_hash="current1" the candidate
    # is incorrectly treated as done because the cached ok=True is
    # paired with a matching crew_hash. This test asserts the
    # production fix lives in eval_agent.py: only the primary
    # aggregator may stamp crew_hash, so an honest production state
    # never has crew_hash AND ok=True without an aggregator entry.
    #
    # We verify the StateDB-side check would correctly skip such a
    # candidate (it's "done"). The fix prevents the bad state from
    # being constructed in the first place — see
    # tests/test_aggregator_as_agent.py::test_only_primary_aggregator_stamps_crew_hash
    skipped = db.get_work(
        "eval", crew="v2-default", expected_crew_hash="current1",
    )
    assert 3001 not in skipped, (
        "StateDB correctly trusts crew_hash+ok as 'done'. The bug "
        "must be prevented at the writer level (eval_agent.py)."
    )


def test_expected_crew_hash_empty_stored_treated_as_stale():
    """A candidate with eval.{crew}.ok=True but no crew_hash field at all
    (truly legacy provenance) is also treated as stale when an expected
    crew_hash is supplied — the absence of the hash means we can't prove
    the cached ok matches the current crew."""
    db = _make_db()
    db._candidates[2001] = {
        "screen": {"v2-default": {"ok": True, "tier": "average"}},
        "md": {"ok": True},
        "txt": {"ok": True},
        "eval": {"v2-default": {"ok": True}},  # no crew_hash
    }
    db._recompute_global()

    # Without expected_crew_hash: skipped (legacy behavior preserved)
    assert 2001 not in db.get_work("eval", crew="v2-default")
    # With expected_crew_hash: queued (stored crew_hash empty → mismatch)
    queued = db.get_work(
        "eval", crew="v2-default", expected_crew_hash="anyhash",
    )
    assert 2001 in queued


def test_diagnostics_reports_allocations():
    """get_diagnostics reports allocation status."""
    import time as _time
    db = _make_db()
    _seed_candidates(db, 10)
    batch = db.allocate_work("eval-agent-a", limit=5, work_stage="eval")

    diag = db.get_diagnostics()
    assert diag["total_allocated"] == 5
    assert "eval-agent-a" in diag["allocations_by_stage"]
    assert diag["allocations_by_stage"]["eval-agent-a"]["allocated"] == 5
    assert diag["stale_count"] == 0  # fresh allocations

    # Backdate to make them stale (>120s for stale detection)
    for cid in batch:
        db._allocated["eval-agent-a"][cid] = _time.time() - 200

    diag = db.get_diagnostics()
    assert diag["stale_count"] == 5
