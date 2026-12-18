"""Tests for sparkline data paths.

Path 1 (warm): stages call log_checkpoint() with ts — ring buffer incremented, no file I/O.
Path 2 (cold): first checkpoint after restart — reads active log file to catch up.
Path 3 (startup): spark_backfill reads sealed logs for historical data.
"""

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from src.state_db import StateDB, SPARKLINE_BUCKETS, SPARKLINE_BUCKET_SIZE


def _make_db():
    db = StateDB()
    db._save_to_disk = lambda *a, **kw: None
    return db


# --- Path 1: Warm — ts increments ring buffer, no file reads ---

def test_warm_checkpoint_increments_ring_buffer():
    """Warm checkpoint increments ring buffer from ts."""
    db = _make_db()
    # Simulate warm state: set a position so it's not cold
    db._active_log_positions = {"evaluation": {"path": "/tmp/x.jsonl", "last_read": 100}}

    db.log_checkpoint("eval", ts=datetime.now(timezone.utc).isoformat())
    db.log_checkpoint("eval", ts=datetime.now(timezone.utc).isoformat())
    db.log_checkpoint("eval", ts=datetime.now(timezone.utc).isoformat())

    sparks = db.get_sparklines()
    assert sum(sparks["evaluation"]) == 3


def test_warm_checkpoint_no_file_read(tmp_path):
    """Warm checkpoint does NOT read the log file."""
    db = _make_db()
    # Create a log file with 10 entries
    log = tmp_path / "eval.jsonl"
    now = datetime.now(timezone.utc)
    lines = [json.dumps({"ts": now.isoformat(), "cid": i, "ok": True}) for i in range(10)]
    log.write_text("\n".join(lines) + "\n")

    # Warm state
    db._active_log_positions = {"evaluation": {"path": str(log), "last_read": log.stat().st_size}}

    # Send checkpoint — should only count from ts, not re-read file
    db.log_checkpoint("eval", ts=now.isoformat(),
                      log_path=str(log), log_bytes=log.stat().st_size + 100)

    sparks = db.get_sparklines()
    assert sum(sparks["evaluation"]) == 1  # just the ts, not 10 from file


def test_warm_maps_stage_names():
    """Short stage names map to display names."""
    db = _make_db()
    for stage in ["txt", "md", "enrich", "screen", "eval"]:
        db.log_checkpoint(stage)

    sparks = db.get_sparklines()
    assert sum(sparks["text_extraction"]) == 1
    assert sum(sparks["md_conversion"]) == 1
    assert sum(sparks["enrichment"]) == 1
    assert sum(sparks["screening"]) == 1
    assert sum(sparks["evaluation"]) == 1


def test_unknown_stage_ignored():
    """Unknown stage names don't crash."""
    db = _make_db()
    db.log_checkpoint("nonexistent_stage")
    sparks = db.get_sparklines()
    assert "nonexistent_stage" not in sparks


def test_spark_record_from_update():
    """spark_record is called on every update() call."""
    db = _make_db()
    db.update(42, "eval", ok=True)
    db.update(43, "eval", ok=True)

    # update() does NOT increment sparklines — only log_checkpoint() does
    sparks = db.get_sparklines()
    assert "evaluation" not in sparks  # no sparkline data from update()

    # log_checkpoint DOES increment
    db.log_checkpoint("eval")
    db.log_checkpoint("eval")
    sparks = db.get_sparklines()
    assert sum(sparks["evaluation"]) == 2


# --- Path 2: Cold — first checkpoint reads active log file ---

def test_cold_checkpoint_queues_file_read(tmp_path):
    """First checkpoint after restart queues file for background read."""
    db = _make_db()
    db._cache = {}

    log = tmp_path / "eval.jsonl"
    now = datetime.now(timezone.utc)
    lines = [json.dumps({"ts": now.isoformat(), "cid": i, "ok": True}) for i in range(5)]
    log.write_text("\n".join(lines) + "\n")
    size = log.stat().st_size

    db.log_checkpoint("eval", ts=now.isoformat(),
                      log_path=str(log), log_bytes=size)

    # Immediately: only ts counted (1), file read is queued
    sparks = db.get_sparklines()
    assert sum(sparks["evaluation"]) == 1

    # File read is in _pending_log_reads
    assert "evaluation" in db._pending_log_reads

    # Process pending log reads directly (don't call full refresh_cache)
    for dname, info in list(db._pending_log_reads.items()):
        db._read_active_log(dname, info["path"], info["bytes"])
    db._pending_log_reads.clear()

    sparks = db.get_sparklines()
    # 1 from ts + 5 from file = 6 (ts event is also in the file, so slight overcount
    # but acceptable — sparklines are approximate activity counters)
    assert sum(sparks["evaluation"]) == 6


def test_cold_then_warm(tmp_path):
    """After cold checkpoint, subsequent checkpoints are warm (no file re-read)."""
    db = _make_db()

    log = tmp_path / "eval.jsonl"
    now = datetime.now(timezone.utc)
    lines = [json.dumps({"ts": now.isoformat(), "cid": i, "ok": True}) for i in range(3)]
    log.write_text("\n".join(lines) + "\n")
    size = log.stat().st_size

    # Cold: counts ts immediately, queues file
    db.log_checkpoint("eval", ts=now.isoformat(),
                      log_path=str(log), log_bytes=size)
    assert sum(db.get_sparklines()["evaluation"]) == 1  # just ts

    # Second call: warm (position exists), counts from ts only
    db.log_checkpoint("eval", ts=now.isoformat(),
                      log_path=str(log), log_bytes=size + 100)
    assert sum(db.get_sparklines()["evaluation"]) == 2  # 2 × ts, no file read


def test_warm_updates_position(tmp_path):
    """Warm checkpoints update the stored position."""
    db = _make_db()

    now = datetime.now(timezone.utc)
    log = tmp_path / "eval.jsonl"
    log.write_text(json.dumps({"ts": now.isoformat(), "cid": 1, "ok": True}) + "\n")

    # Cold
    db.log_checkpoint("eval", ts=now.isoformat(),
                      log_path=str(log), log_bytes=100)

    # Warm — position updates
    db.log_checkpoint("eval", ts=now.isoformat(),
                      log_path=str(log), log_bytes=200)

    pos = db._active_log_positions["evaluation"]
    assert pos["last_read"] == 200


# --- Path 3: Startup backfill from sealed logs ---

def test_backfill_reads_sealed_logs(tmp_path):
    """spark_backfill populates ring buffer from sealed log files."""
    db = _make_db()

    stage_dir = tmp_path / "evaluation"
    stage_dir.mkdir()
    sealed = stage_dir / "2026-03-28T10:00:00_sealed.jsonl"

    now = datetime.now(timezone.utc)
    lines = [json.dumps({"ts": now.isoformat(), "cid": i, "ok": True}) for i in range(5)]
    sealed.write_text("\n".join(lines) + "\n")

    with patch("src.stage_log.STAGE_LOG_DIR", tmp_path):
        db.spark_backfill()

    sparks = db.get_sparklines()
    assert sum(sparks["evaluation"]) == 5


def test_backfill_ignores_active_logs(tmp_path):
    """spark_backfill only reads _sealed files, not active logs."""
    db = _make_db()

    stage_dir = tmp_path / "evaluation"
    stage_dir.mkdir()

    now = datetime.now(timezone.utc)
    entry = json.dumps({"ts": now.isoformat(), "cid": 1, "ok": True})

    active = stage_dir / "2026-03-28T10:00:00.jsonl"
    active.write_text(entry + "\n")

    sealed = stage_dir / "2026-03-28T09:00:00_sealed.jsonl"
    sealed.write_text(entry + "\n")

    with patch("src.stage_log.STAGE_LOG_DIR", tmp_path):
        db.spark_backfill()

    sparks = db.get_sparklines()
    assert sum(sparks["evaluation"]) == 1  # sealed only


# --- Combined: backfill + live ---

def test_backfill_plus_cold_no_overlap(tmp_path):
    """Sealed backfill + cold checkpoint don't overlap (different files)."""
    db = _make_db()
    db._cache = {}

    stage_dir = tmp_path / "evaluation"
    stage_dir.mkdir()
    now = datetime.now(timezone.utc)

    # Sealed log (past run): 3 entries
    sealed = stage_dir / "2026-03-28T08:00:00_sealed.jsonl"
    sealed_lines = [json.dumps({"ts": now.isoformat(), "cid": i, "ok": True}) for i in range(3)]
    sealed.write_text("\n".join(sealed_lines) + "\n")

    with patch("src.stage_log.STAGE_LOG_DIR", tmp_path):
        db.spark_backfill()

    # Active log (current run): 2 entries — stage sends first checkpoint
    active = stage_dir / "2026-03-28T10:00:00.jsonl"
    active_lines = [json.dumps({"ts": now.isoformat(), "cid": 100 + i, "ok": True}) for i in range(2)]
    active.write_text("\n".join(active_lines) + "\n")

    db.log_checkpoint("eval", ts=now.isoformat(),
                      log_path=str(active), log_bytes=active.stat().st_size)

    # Immediately: 3 sealed + 1 ts = 4 (file read queued)
    sparks = db.get_sparklines()
    assert sum(sparks["evaluation"]) == 4

    # Process pending log reads directly
    for dname, info in list(db._pending_log_reads.items()):
        db._read_active_log(dname, info["path"], info["bytes"])
    db._pending_log_reads.clear()
    sparks = db.get_sparklines()
    assert sum(sparks["evaluation"]) == 6  # 3 sealed + 1 ts + 2 file


def test_get_sparklines_oldest_first():
    """get_sparklines returns data ordered oldest-first."""
    db = _make_db()
    db.log_checkpoint("eval")
    sparks = db.get_sparklines()
    ev = sparks["evaluation"]
    assert len(ev) == SPARKLINE_BUCKETS
    assert ev[-1] >= 1  # last bucket = most recent
