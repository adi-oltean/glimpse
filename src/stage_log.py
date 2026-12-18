"""Per-stage sealed log protocol.

Each process owns a log directory: logs/stages/<stage>/
Each run creates a new file: <timestamp>.jsonl
Active log = being written to by the running process.
When process exits/restarts, rename to <timestamp>_sealed.jsonl
Only _sealed files are readable by others (StateDB, web server).

Log entry format: {ts, cid, ok, duration_ms, model, cost, error, details}
"""

import json
import logging
import time
import atexit
from datetime import datetime, timezone
from pathlib import Path

from src.config import LOGS_DIR

logger = logging.getLogger(__name__)

STAGE_LOG_DIR = LOGS_DIR / "stages"

# Active log handles per stage (process-local)
_active_logs: dict[str, Path] = {}


def _ensure_log(stage: str) -> Path:
    """Get or create active log file for a stage."""
    if stage in _active_logs:
        return _active_logs[stage]

    log_dir = STAGE_LOG_DIR / stage
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    path = log_dir / f"{ts}.jsonl"
    _active_logs[stage] = path
    return path


def log_activity(stage: str, candidate_id: int, ok: bool = True,
                 duration_ms: float = 0, model: str = "", cost: float = 0,
                 error: str = "", details: str = "") -> None:
    """Append one entry to the active log for a stage, then notify StateDB."""
    path = _ensure_log(stage)
    entry = {"ts": datetime.now(timezone.utc).isoformat(), "cid": candidate_id, "ok": ok}
    if duration_ms: entry["duration_ms"] = round(duration_ms, 1)
    if model: entry["model"] = model
    if cost: entry["cost"] = round(cost, 6)
    if error: entry["error"] = error
    if details: entry["details"] = details
    try:
        with open(path, "a") as f:
            f.write(json.dumps(entry) + "\n")
            f.flush()
            safe_bytes = f.tell()
        # Notify StateDB: event data (live ring buffer) + log position (restart recovery)
        try:
            from src.statedb_client import log_checkpoint
            log_checkpoint(stage, ts=entry["ts"],
                           log_path=str(path), log_bytes=safe_bytes,
                           cost=cost)
        except Exception:
            pass  # StateDB might be down — recovers from active logs on restart
    except Exception:
        pass


def seal_all() -> None:
    """Seal all active logs (rename to _sealed). Call on process exit."""
    for stage, path in list(_active_logs.items()):
        if path.exists():
            sealed = path.with_name(path.stem + "_sealed.jsonl")
            try:
                path.rename(sealed)
                logger.debug("Sealed %s", sealed)
            except Exception:
                pass
    _active_logs.clear()


# Auto-seal on process exit
atexit.register(seal_all)


def seal_orphans() -> int:
    """Seal any non-sealed log files that have no owning process.

    Called by StateDB on startup before spark_backfill(). Catches files
    orphaned by SIGKILL/crash/OOM where atexit didn't run.
    """
    count = 0
    if not STAGE_LOG_DIR.is_dir():
        return 0
    # Collect all active log paths owned by THIS process
    my_paths = set(str(p) for p in _active_logs.values())
    for stage_dir in STAGE_LOG_DIR.iterdir():
        if not stage_dir.is_dir():
            continue
        for path in stage_dir.glob("*.jsonl"):
            if "_sealed" in path.name:
                continue
            if str(path) in my_paths:
                continue  # owned by us, don't seal
            # Truncate corrupt trailing line (from SIGKILL mid-write)
            try:
                with open(path, "rb") as f:
                    data = f.read()
                if data and not data.endswith(b"\n"):
                    # Last line is incomplete — truncate to last complete line
                    last_nl = data.rfind(b"\n")
                    if last_nl >= 0:
                        with open(path, "wb") as f:
                            f.write(data[:last_nl + 1])
                        logger.info("Truncated corrupt tail: %s", path)
                    else:
                        # No complete lines at all — skip this file
                        continue
            except Exception:
                pass
            sealed = path.with_name(path.stem + "_sealed.jsonl")
            try:
                path.rename(sealed)
                count += 1
                logger.info("Sealed orphan: %s", sealed)
            except Exception:
                pass
    return count


def read_sparkline(stage: str, buckets: int = 48, bucket_size: int = 1800) -> list[int]:
    """Read activity counts from sealed logs for a stage.

    Only reads _sealed files (not active logs owned by running processes).
    Returns counts oldest-first (left=past, right=present).
    """
    log_dir = STAGE_LOG_DIR / stage
    if not log_dir.is_dir():
        # Fallback: check old flat file location
        flat = STAGE_LOG_DIR / f"{stage}.jsonl"
        if flat.exists():
            return _read_sparkline_from_file(flat, buckets, bucket_size)
        return [0] * buckets

    now = datetime.now(timezone.utc)
    max_age = buckets * bucket_size
    counts = [0] * buckets

    for path in log_dir.glob("*_sealed.jsonl"):
        try:
            with open(path) as f:
                for line in f:
                    try:
                        entry = json.loads(line)
                        ts = datetime.fromisoformat(entry["ts"])
                        age_s = (now - ts).total_seconds()
                        if age_s > max_age or age_s < 0:
                            continue
                        idx = int(age_s / bucket_size)
                        if 0 <= idx < buckets:
                            counts[idx] += 1
                    except Exception:
                        pass
        except Exception:
            pass

    counts.reverse()
    return counts


def _read_sparkline_from_file(path: Path, buckets: int, bucket_size: int) -> list[int]:
    """Read sparkline from a single flat log file (backward compat)."""
    now = datetime.now(timezone.utc)
    max_age = buckets * bucket_size
    counts = [0] * buckets
    try:
        with open(path) as f:
            for line in f:
                try:
                    entry = json.loads(line)
                    ts = datetime.fromisoformat(entry["ts"])
                    age_s = (now - ts).total_seconds()
                    if age_s > max_age or age_s < 0:
                        continue
                    idx = int(age_s / bucket_size)
                    if 0 <= idx < buckets:
                        counts[idx] += 1
                except Exception:
                    pass
    except Exception:
        pass
    counts.reverse()
    return counts


def read_recent(stage: str, limit: int = 10) -> list[dict]:
    """Read most recent entries from sealed logs. For stage detail panel."""
    log_dir = STAGE_LOG_DIR / stage
    if not log_dir.is_dir():
        return []

    # Get all sealed files, sorted by modification time (newest first)
    sealed = sorted(log_dir.glob("*_sealed.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
    entries = []
    for path in sealed:
        try:
            # Read tail
            with open(path, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                read_size = min(size, 50_000)
                f.seek(max(0, size - read_size))
                tail = f.read().decode(errors="replace")
            for line in reversed(tail.splitlines()):
                try:
                    entries.append(json.loads(line))
                    if len(entries) >= limit:
                        return entries
                except Exception:
                    pass
        except Exception:
            pass

    return entries
