"""Per-candidate pipeline state tracking.

Each candidate has a lightweight YAML file in glimpse-data/candidates/{id}/state.yaml
tracking what happened at each pipeline stage: timestamp, success, input hash,
model used, etc.

This is the single source of truth for pipeline progress. The status page
reads these files to compute aggregate stats.
"""

import hashlib
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.config import GLIMPSE_DATA_DIR
from src.yaml_io import load_yaml

logger = logging.getLogger(__name__)


def _state_path(candidate_id: int) -> Path:
    from src.candidate_paths import state_path
    return state_path(candidate_id)


def _hash_file(path: Path) -> str:
    """First 8 chars of MD5 of file content."""
    if not path.exists():
        return ""
    h = hashlib.md5(path.read_bytes()).hexdigest()
    return h[:8]


def _hash_text(text: str) -> str:
    """First 8 chars of MD5 of string content."""
    return hashlib.md5(text.encode()).hexdigest()[:8]


def compute_index_hash(state: dict) -> str:
    """Compute a content hash from the entire state.yaml contents.

    Hashes the full serialized state (excluding index_hash itself and
    volatile 'at' timestamps). Any meaningful field change — stage hashes,
    ok/fail status, tier, scores, GH data, intern flag — changes this hash,
    triggering the indexer to re-index.
    """
    import json

    def _strip_volatile(obj):
        """Remove 'at' timestamps so re-runs with same results don't trigger re-index."""
        if isinstance(obj, dict):
            return {k: _strip_volatile(v) for k, v in sorted(obj.items()) if k not in ("at", "index_hash")}
        if isinstance(obj, list):
            return [_strip_volatile(v) for v in obj]
        return obj

    stable = _strip_volatile(state)
    return hashlib.md5(json.dumps(stable, sort_keys=True, default=str).encode()).hexdigest()[:12]


LOCK_TIMEOUT = 30  # seconds before a .lock file is considered stale


def _locked_read_write(path: Path, fn):
    """Read-modify-write a YAML file with .lock file locking.

    Prevents concurrent processes from corrupting the file.
    Uses a .lock file that's easy to inspect and manually remove.
    Stale locks (>30s old) are automatically broken.
    """
    import time as _time

    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")

    # Acquire lock (spin with backoff)
    for attempt in range(100):
        try:
            # Create lock file exclusively (fails if exists)
            import sys
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            lock_info = f"pid={os.getpid()}\ncmd={' '.join(sys.argv)}\ntime={datetime.now(timezone.utc).isoformat()}\n"
            os.write(fd, lock_info.encode())
            os.close(fd)
            break
        except FileExistsError:
            # Check if lock is stale
            try:
                age = _time.time() - os.path.getmtime(str(lock_path))
                if age > LOCK_TIMEOUT:
                    logger.warning("Breaking stale lock %s (age %.0fs)", lock_path, age)
                    os.unlink(str(lock_path))
                    continue
            except OSError:
                pass
            _time.sleep(0.1 + attempt * 0.05)
    else:
        logger.error("Failed to acquire lock %s after 100 attempts", lock_path)
        # Proceed without lock rather than deadlock
        lock_path = None

    try:
        # Read current state
        data = {}
        if path.exists():
            with open(path) as f:
                data = load_yaml(f) or {}

        # Apply update
        result = fn(data)

        # Write back
        with open(path, "w") as f:
            yaml.dump(result, f, default_flow_style=False, sort_keys=False)

        return result
    finally:
        # Release lock
        if lock_path:
            try:
                os.unlink(str(lock_path))
            except OSError:
                pass


def load_state(candidate_id: int) -> dict:
    path = _state_path(candidate_id)
    if path.exists():
        with open(path) as f:
            data = load_yaml(f)
        return data if data else {}
    return {}


def save_state(candidate_id: int, state: dict) -> None:
    path = _state_path(candidate_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        yaml.dump(state, f, default_flow_style=False, sort_keys=False)


# Plan 18 P9 cleanup: `update_state()` removed. It was a fallback path
# that tried StateDB first then locked-disk-write second; nothing in the
# codebase imported it. All state updates go through statedb_client.update
# directly (which is the canonical writer per plan 18 R7/R8).


def get_aggregate_stats() -> dict:
    """Compute aggregate pipeline stats from all state files.

    Returns dict with per-stage counts. Fast enough for ~5000 files.
    """
    from src.candidate_paths import CANDIDATES_BASE
    if not CANDIDATES_BASE.exists():
        return {}

    total = 0
    stages = {
        "txt": {"ok": 0, "fail": 0, "pending": 0},
        "md": {"ok": 0, "fail": 0, "pending": 0},
        "enrich": {"ok": 0, "fail": 0, "pending": 0},
        "screen": {"ok": 0, "fail": 0, "pending": 0},
        "eval": {"ok": 0, "fail": 0, "pending": 0},
    }
    models = {}  # stage -> model -> count
    stragglers = []  # candidates stuck in a stage

    now = datetime.now(timezone.utc)

    for cdir in CANDIDATES_BASE.iterdir():
        if not cdir.is_dir():
            continue
        state_file = cdir / "state.yaml"
        if not state_file.exists():
            continue
        total += 1
        try:
            with open(state_file) as f:
                state = load_yaml(f) or {}
        except Exception:
            continue

        for stage_name in stages:
            stage_data = state.get(stage_name)
            if stage_data is None:
                stages[stage_name]["pending"] += 1
            elif stage_data.get("ok"):
                stages[stage_name]["ok"] += 1
                model = stage_data.get("model", "unknown")
                key = f"{stage_name}:{model}"
                models[key] = models.get(key, 0) + 1
            elif stage_data.get("reason") in ("pending", "no_source"):
                stages[stage_name]["pending"] += 1
            else:
                stages[stage_name]["fail"] += 1

            # Straggler detection: started but not completed for >30 min
            if stage_data and stage_data.get("started") and not stage_data.get("ok"):
                try:
                    started = datetime.fromisoformat(stage_data["started"])
                    if (now - started).total_seconds() > 1800:
                        stragglers.append({
                            "candidate_id": cdir.name,
                            "stage": stage_name,
                            "started": stage_data["started"],
                        })
                except Exception:
                    pass

    return {
        "total": total,
        "stages": stages,
        "models": models,
        "stragglers": stragglers[:20],
    }
