"""In-memory pipeline state database.

Single source of truth for pipeline progress. Backed by per-candidate
YAML files in glimpse-data/candidates/{id}/state.yaml. Loaded once at startup,
updated incrementally as pipeline stages process candidates.

Provides:
- O(1) per-candidate state lookup
- Pre-computed global aggregates (no scanning)
- Callbacks on state changes (for SSE push to UI)
- Thread-safe for concurrent pipeline stages

Usage:
    from src.state_db import db
    db.get(candidate_id)                    # per-candidate state
    db.global_stats()                       # aggregated counts
    db.update(candidate_id, "screen", ok=True, tier="average")
"""

import logging
import threading
import json
import os
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.config import GLIMPSE_DATA_DIR
from src.yaml_io import load_yaml

logger = logging.getLogger(__name__)

# STATE_DIR removed — state files live in candidates/{id}/state.yaml now

STAGES = ["txt", "md", "enrich", "pre-screen", "screen", "eval"]

# Dependency graph: stage -> list of prerequisite stages that must be ok
STAGE_DEPS = {
    "txt": [],               # needs CV file (checked at sync time)
    "md": ["txt"],            # needs text extraction done
    "enrich": ["txt"],        # needs text extraction done
    "pre-screen": ["enrich"], # pre-screening needs enrichment done
    "screen": ["pre-screen"], # full screening needs pre-screening passed
    "eval": ["screen", "md"], # needs full screening + MD done
}

REJECT_TIERS = {"below_average", "flagged"}

# Reverse dependency graph: stage -> stages that depend on it
STAGE_DEPENDENTS: dict[str, list[str]] = {}
for _s, _deps in STAGE_DEPS.items():
    for _d in _deps:
        STAGE_DEPENDENTS.setdefault(_d, []).append(_s)


SPARKLINE_BUCKETS = 48       # number of buckets
SPARKLINE_BUCKET_SIZE = 3600  # seconds per bucket (1hr × 48 = 48hr window)

# Display names for stage sparklines (matches log dir names)
DISPLAY_NAMES = {
    "txt": "text_extraction", "md": "md_conversion",
    "enrich": "enrichment", "pre-screen": "pre-screen",
    "screen": "screening", "eval": "evaluation",
}


class StateDB:
    """In-memory pipeline state with file-backed persistence."""

    def __init__(self):
        import secrets
        self._lock = threading.Lock()
        self.epoch: str = secrets.token_hex(4)  # 8-char hex, new on every startup
        self._candidates: dict[int, dict] = {}  # candidate_id -> state dict
        self._global: dict[str, dict[str, int]] = {}  # stage -> {ok, fail, pending}
        self._loaded = False
        self._state_dirty: set[int] = set()  # candidate IDs with unsaved state changes
        self._callbacks: list = []  # list of fn(candidate_id, stage, state)
        self._last_update: float = 0
        # Work allocation: stage -> {cid -> allocated_at_timestamp}
        self._allocated: dict[str, dict[int, float]] = {}
        self.ALLOCATION_TTL = 300  # 5 minutes
        # Backoff: candidate IDs excluded from work/allocation/disk writes
        self._backoff: dict[int, float] = {}  # cid -> expiry_timestamp
        self._load_backoff_file()
        # Cost tracking from usage logs (authoritative source)
        self._cost_cache: dict | None = None
        self._cost_cache_ts: float = 0
        # Per-stage activity ring buffer for sparklines
        self._spark_start: float = time.time()
        self._spark: dict[str, list[int]] = {}  # display_name -> [counts]
        self._spark_last_bucket: dict[str, int] = {}  # display_name -> last bucket index
        # Include eval sub-stages for sparklines
        eval_sub_stages = [
            "eval-advocate-work-history", "eval-advocate-education",
            "eval-advocate-projects", "eval-screener-quality",
            "eval-screener-fit", "eval-composite",
        ]
        all_stages = list(DISPLAY_NAMES.values()) + ["sync", "indexing", "ranking"] + eval_sub_stages
        for s in all_stages:
            self._spark[s] = [0] * SPARKLINE_BUCKETS

    def _spark_bucket(self, ts: float | None = None) -> int:
        """Get ring buffer bucket index for a timestamp (default: now)."""
        elapsed = (ts or time.time()) - self._spark_start
        return int(elapsed / SPARKLINE_BUCKET_SIZE) % SPARKLINE_BUCKETS

    def _spark_clear_stale(self, dname: str) -> None:
        """Clear stale buckets as time advances through the ring buffer.

        When the current bucket index moves past old buckets, those old
        buckets still hold counts from a previous cycle. Clear them so
        sparklines don't show phantom activity from hours ago.
        """
        cur = self._spark_bucket()
        last = self._spark_last_bucket.get(dname, cur)
        if cur == last:
            return
        # Clear all buckets between last+1 and cur (inclusive, circular)
        i = (last + 1) % SPARKLINE_BUCKETS
        while True:
            self._spark[dname][i] = 0
            if i == cur:
                break
            i = (i + 1) % SPARKLINE_BUCKETS
        self._spark_last_bucket[dname] = cur

    def spark_backfill(self) -> None:
        """Backfill sparkline ring buffers + cost totals from sealed logs on startup.

        Only reads sealed files — active log gap is filled when stages
        send their first /log-checkpoint after StateDB starts.
        """
        from src.stage_log import read_sparkline, STAGE_LOG_DIR
        now = time.time()

        for dname in self._spark:
            counts = read_sparkline(dname, buckets=SPARKLINE_BUCKETS, bucket_size=SPARKLINE_BUCKET_SIZE)
            for i, count in enumerate(counts):
                if count > 0:
                    age_buckets = SPARKLINE_BUCKETS - 1 - i
                    ts = now - age_buckets * SPARKLINE_BUCKET_SIZE
                    idx = self._spark_bucket(ts)
                    self._spark[dname][idx] += count

            # (cost tracking moved to _compute_costs from usage logs)

    def log_checkpoint(self, stage: str, ts: str | None = None,
                       log_path: str | None = None, log_bytes: int = 0,
                       cost: float = 0.0) -> None:
        """Record a stage activity event for sparklines + cost tracking.

        Single call from stage after processing a candidate.
        Always counts from ts immediately (O(1), no I/O).

        On cold start (first call with no prior position), queues the active
        log file for background reading on next refresh cycle. This avoids
        blocking the request handler with a potentially large file read.

        Active log reads are safe: files are append-only, bytes 0..N-1 finalized.
        """
        dname = DISPLAY_NAMES.get(stage, stage)
        if dname not in self._spark:
            return

        if not hasattr(self, '_active_log_positions'):
            self._active_log_positions = {}
        if not hasattr(self, '_pending_log_reads'):
            self._pending_log_reads = {}

        # Clear stale buckets before writing (prevents phantom activity from old cycles)
        self._spark_clear_stale(dname)

        # Always count from ts (instant, no I/O)
        ts_val = time.time()
        if ts:
            try:
                ts_val = datetime.fromisoformat(ts).timestamp()
            except Exception:
                pass
        self._spark[dname][self._spark_bucket(ts_val)] += 1

        # Invalidate cost cache so next get_costs() re-reads
        if cost > 0:
            self._cost_cache = None

        pos = self._active_log_positions.get(dname)

        if pos and pos.get("last_read", 0) > 0:
            # Warm: update position
            if log_path and log_bytes > 0:
                pos["path"] = log_path
                pos["last_read"] = log_bytes
        elif log_path and log_bytes > 0:
            # Cold: queue file for background read (don't block request)
            self._pending_log_reads[dname] = {
                "path": log_path, "bytes": log_bytes
            }
            # Set position so next call is warm (current ts already counted)
            self._active_log_positions[dname] = {
                "path": log_path, "last_read": log_bytes
            }

    def _read_active_log(self, dname: str, path: str, up_to_bytes: int) -> None:
        """Read an active log file from 0 to up_to_bytes, populate ring buffer."""
        now = time.time()
        window = SPARKLINE_BUCKETS * SPARKLINE_BUCKET_SIZE
        try:
            with open(path, "rb") as f:
                chunk = f.read(up_to_bytes)
            for line in chunk.decode(errors="replace").splitlines():
                try:
                    entry = json.loads(line)
                    ts_str = entry.get("ts", "")
                    if ts_str:
                        ts_val = datetime.fromisoformat(ts_str).timestamp()
                        age = now - ts_val
                        if 0 <= age <= window:
                            self._spark[dname][self._spark_bucket(ts_val)] += 1
                except Exception:
                    pass
        except Exception as e:
            logger.warning("Failed to read active log %s: %s", path, e)

    def get_sparklines(self) -> dict[str, list[int]]:
        """Return sparkline data for all stages, oldest-first."""
        cur = self._spark_bucket()
        result = {}
        for dname, buckets in self._spark.items():
            # Clear stale buckets before reading
            self._spark_clear_stale(dname)
            ordered = []
            for i in range(SPARKLINE_BUCKETS):
                idx = (cur + 1 + i) % SPARKLINE_BUCKETS
                ordered.append(buckets[idx])
            if any(c > 0 for c in ordered):
                result[dname] = ordered
        return result

    def get_costs(self) -> dict:
        """Return cost summary from usage logs (authoritative source).

        Cached for 60s to avoid re-reading all log files on every poll.
        """
        now = time.time()
        if self._cost_cache and now - self._cost_cache_ts < 60:
            return self._cost_cache
        self._cost_cache = self._compute_costs()
        self._cost_cache_ts = now
        return self._cost_cache

    def _compute_costs(self) -> dict:
        """Read all usage log files and compute cost breakdown."""
        from src.config import LOGS_DIR
        from datetime import datetime as dt, timezone

        usage_dir = LOGS_DIR / "usage"
        total_cost = 0.0
        total_calls = 0
        per_stage: dict[str, dict] = {}
        per_model: dict[str, dict] = {}
        per_day: dict[str, float] = {}
        today = dt.now(timezone.utc).strftime("%Y-%m-%d")
        today_cost = 0.0
        today_calls = 0

        if not usage_dir.is_dir():
            return {"total_cost": 0, "total_calls": 0, "today_cost": 0,
                    "today_calls": 0, "per_stage": {}, "per_model": {},
                    "per_day": {}}

        for path in sorted(usage_dir.glob("*.jsonl")):
            day = path.stem
            day_cost = 0.0
            with open(path) as f:
                for line in f:
                    try:
                        entry = json.loads(line)
                        cost = entry.get("estimated_cost_usd", 0) or 0
                        total_cost += cost
                        total_calls += 1
                        day_cost += cost

                        step = entry.get("step", "other")
                        if step not in per_stage:
                            per_stage[step] = {"cost": 0.0, "calls": 0}
                        per_stage[step]["cost"] += cost
                        per_stage[step]["calls"] += 1

                        model = entry.get("model", "unknown")
                        if model not in per_model:
                            per_model[model] = {"cost": 0.0, "calls": 0}
                        per_model[model]["cost"] += cost
                        per_model[model]["calls"] += 1

                        if day == today:
                            today_cost += cost
                            today_calls += 1
                    except Exception:
                        pass
            per_day[day] = round(day_cost, 2)

        # Round for display
        for v in per_stage.values():
            v["cost"] = round(v["cost"], 4)
        for v in per_model.values():
            v["cost"] = round(v["cost"], 4)

        return {
            "total_cost": round(total_cost, 2),
            "total_calls": total_calls,
            "today_cost": round(today_cost, 2),
            "today_calls": today_calls,
            "per_stage": per_stage,
            "per_model": per_model,
            "per_day": per_day,
        }

    def load(self) -> int:
        """Load candidate state. Trusts msgpack cache as authoritative.

        Fast path (cache exists): load .state_cache.msgpack (~100ms),
        spot-check a few state.yaml files to verify integrity.
        Slow path (no cache or corrupt): load all state.yaml files (~17s).

        No mtime-based delta detection — cache is trusted because StateDB
        is the only writer. state.yaml is the backup, not the primary.
        """
        import msgpack
        from src.config import CANDIDATES_DIR as CAND_DIR

        cache_path = GLIMPSE_DATA_DIR / ".state_cache.msgpack"

        with self._lock:
            loaded_from_cache = False
            if cache_path.exists():
                try:
                    with open(cache_path, "rb") as f:
                        raw = msgpack.unpackb(f.read(), raw=False)
                    self._candidates = {int(k): v for k, v in raw.items()}
                    loaded_from_cache = True
                    logger.info("StateDB: loaded %d candidates from cache", len(self._candidates))
                except Exception as e:
                    logger.warning("StateDB: cache load failed: %s", e)
                    self._candidates = {}

            # Spot-check: verify cache integrity against a few state.yaml files
            if loaded_from_cache and CAND_DIR.exists():
                if not self._verify_cache_sample(CAND_DIR):
                    logger.warning("StateDB: cache verification FAILED, full reload")
                    loaded_from_cache = False
                    self._candidates = {}

            # Cold start or failed verification: full YAML scan
            if not loaded_from_cache:
                if CAND_DIR.exists():
                    for cdir in CAND_DIR.iterdir():
                        if not cdir.is_dir():
                            continue
                        state_file = cdir / "state.yaml"
                        if not state_file.exists():
                            continue
                        try:
                            cid = int(cdir.name)
                            with open(state_file) as f:
                                state = load_yaml(f) or {}
                            self._candidates[cid] = state
                        except Exception:
                            pass
                logger.info("StateDB: loaded %d candidates from YAML (cold start)", len(self._candidates))
                self._save_state_cache()

            self._recompute_global()
            self._loaded = True
            self._last_update = time.time()

        logger.info("StateDB loaded %d candidates total", len(self._candidates))
        self.discover_new_candidates()
        return len(self._candidates)

    def discover_new_candidates(self) -> int:
        """Find candidate dirs not yet in _candidates and register them.

        GH sync creates profile.yaml + cv.pdf but no state.yaml.
        Without this, new candidates are invisible to get_work().
        """
        from src.config import CANDIDATES_DIR as CAND_DIR
        if not CAND_DIR.exists():
            return 0
        added = 0
        for cdir in CAND_DIR.iterdir():
            if not cdir.is_dir():
                continue
            try:
                cid = int(cdir.name)
            except ValueError:
                continue
            if cid in self._candidates:
                continue
            # Must have at least a profile or CV to be a real candidate
            if not (cdir / "profile.yaml").exists():
                continue
            self._candidates[cid] = {}
            added += 1
        if added:
            self._recompute_global()
            self._last_update = time.time()
            logger.info("Discovered %d new candidates from GH sync", added)
        return added

    def _verify_cache_sample(self, cand_dir, sample_size: int = 5) -> bool:
        """Spot-check cache against state.yaml files using index_hash."""
        import random
        cids = list(self._candidates.keys())
        if not cids:
            return True
        sample = random.sample(cids, min(sample_size, len(cids)))
        for cid in sample:
            state_file = cand_dir / str(cid) / "state.yaml"
            if not state_file.exists():
                continue
            try:
                with open(state_file) as f:
                    disk_state = load_yaml(f) or {}
                cached_hash = self._candidates[cid].get("index_hash", "")
                disk_hash = disk_state.get("index_hash", "")
                if cached_hash and disk_hash and cached_hash != disk_hash:
                    logger.warning("Cache mismatch for %d: cache=%s disk=%s", cid, cached_hash, disk_hash)
                    return False
            except Exception:
                pass
        return True

    def _save_state_cache(self) -> None:
        """Write consolidated state cache to msgpack."""
        import msgpack
        cache_path = GLIMPSE_DATA_DIR / ".state_cache.msgpack"
        try:
            data = {str(k): v for k, v in self._candidates.items()}
            with open(cache_path, "wb") as f:
                f.write(msgpack.packb(data, use_bin_type=True))
            logger.info("StateDB: saved state cache (%d candidates)", len(self._candidates))
        except Exception as e:
            logger.warning("StateDB: state cache write failed: %s", e)

    def get(self, candidate_id: int) -> dict:
        """Get state for a single candidate. O(1)."""
        return self._candidates.get(candidate_id, {})

    def get_all(self) -> dict[int, dict]:
        """Get all candidate states. For bulk operations only."""
        return dict(self._candidates)

    def backoff(self, candidate_ids: list[int], duration_seconds: int = 300,
                persistent: bool = False) -> int:
        """Exclude candidates from work queues and disk writes.

        If persistent=True, writes to .backoff file and survives restarts.
        Otherwise expires after duration_seconds.
        """
        expiry = float("inf") if persistent else time.time() + duration_seconds
        with self._lock:
            for cid in candidate_ids:
                self._backoff[cid] = expiry
        if persistent:
            self._save_backoff_file()
        logger.info("Backoff: %d candidates excluded (%s)",
                     len(candidate_ids), "persistent" if persistent else f"{duration_seconds}s")
        return len(candidate_ids)

    def release_backoff(self, candidate_ids: list[int] | None = None) -> int:
        """Release candidates from backoff and reload their state from disk.

        If candidate_ids is None, releases all.
        """
        with self._lock:
            if candidate_ids is None:
                released = list(self._backoff.keys())
                self._backoff.clear()
            else:
                released = [cid for cid in candidate_ids if cid in self._backoff]
                for cid in released:
                    del self._backoff[cid]

        # Reload from disk for released candidates
        from src.candidate_paths import state_path
        reloaded = 0
        for cid in released:
            path = state_path(cid)
            if path.exists():
                try:
                    with open(path) as f:
                        state = load_yaml(f) or {}
                    with self._lock:
                        self._candidates[cid] = state
                    reloaded += 1
                except Exception as e:
                    logger.warning("Backoff release: failed to reload %d: %s", cid, e)

        if reloaded:
            self._recompute_global()
            self._last_update = time.time()
        self._save_backoff_file()  # update persistent file
        logger.info("Backoff released: %d candidates, %d reloaded from disk", len(released), reloaded)
        return len(released)

    BACKOFF_FILE = GLIMPSE_DATA_DIR / ".backoff"

    def _load_backoff_file(self) -> None:
        """Load persistent backoff list from .backoff file.

        File format: one candidate ID per line. No expiry — persists until
        explicitly released. Migration scripts create this file before
        calling /backoff, and it survives StateDB restarts.
        """
        if not self.BACKOFF_FILE.exists():
            return
        try:
            for line in self.BACKOFF_FILE.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    cid = int(line)
                    # Persistent = no expiry (far future)
                    self._backoff[cid] = float("inf")
            if self._backoff:
                logger.info("Loaded %d persistent backoff IDs from %s",
                            len(self._backoff), self.BACKOFF_FILE)
        except Exception as e:
            logger.warning("Failed to load backoff file: %s", e)

    def _save_backoff_file(self) -> None:
        """Save persistent (non-expiring) backoff IDs to .backoff file."""
        persistent = [cid for cid, exp in self._backoff.items() if exp == float("inf")]
        if persistent:
            self.BACKOFF_FILE.write_text("\n".join(str(cid) for cid in sorted(persistent)) + "\n")
        elif self.BACKOFF_FILE.exists():
            self.BACKOFF_FILE.unlink()

    def _is_backed_off(self, cid: int) -> bool:
        """Check if a candidate is in backoff (not expired)."""
        expiry = self._backoff.get(cid)
        if expiry is None:
            return False
        if expiry != float("inf") and time.time() >= expiry:
            del self._backoff[cid]
            return False
        return True

    def update(self, candidate_id: int, stage: str, **fields) -> dict:
        """Update a stage for a candidate. Updates memory + disk + global stats.

        Propagates downstream: if a stage fails or rejects, dependent stages
        are marked ineligible/blocked so they never appear as unprocessed.

        Example: db.update(123, "screen", ok=True, tier="average", model="sonnet")
        """
        with self._lock:
            if candidate_id not in self._candidates:
                self._candidates[candidate_id] = {}

            state = self._candidates[candidate_id]
            if stage not in state:
                state[stage] = {}

            state[stage].update(fields)
            state[stage]["at"] = datetime.now(timezone.utc).isoformat()

            # Plan 18 P9 cleanup: _propagate_downstream is a no-op since
            # plan 13 (downstream filtering happens in get_work). Removed.

            from src.pipeline_state import compute_index_hash
            state["index_hash"] = compute_index_hash(state)

            self._recompute_global()
            self._last_update = time.time()
            self._state_dirty.add(candidate_id)

        # Sparklines are NOT incremented here — only via log_checkpoint()
        # from actual stage processing. update() is called for state
        # transitions (propagation, backfill) which are not real activity.

        # Persist to disk (outside lock)
        self._save_to_disk(candidate_id, state)

        # Fire callbacks
        for cb in self._callbacks:
            try:
                cb(candidate_id, stage, state)
            except Exception:
                pass

        return state

    def global_stats(self) -> dict:
        """Get pre-computed global aggregates. O(1)."""
        return {
            "total": len(self._candidates),
            "stages": dict(self._global),
            "last_update": self._last_update,
        }

    def stage_summary(self, stage: str) -> dict:
        """Get summary for a specific stage. O(1)."""
        return self._global.get(stage, {"ok": 0, "fail": 0, "pending": 0})

    def candidates_by_stage_status(self, stage: str, status: str, limit: int = 50) -> list[int]:
        """Get candidate IDs with a specific stage status. O(n) but rarely called.

        Status values: "ok" | "fail" | "unprocessed". The word "pending"
        is obsolete but accepted as an alias for
        "unprocessed" for backward compatibility with old API callers.
        """
        if status == "pending":
            status = "unprocessed"
        results = []
        for cid, state in self._candidates.items():
            stage_data = state.get(stage)
            if status == "ok" and stage_data and stage_data.get("ok"):
                results.append(cid)
            elif status == "fail" and stage_data and not stage_data.get("ok") and stage_data.get("reason") not in ("no_source", None):
                results.append(cid)
            elif status == "unprocessed" and (stage_data is None or stage_data.get("reason") == "no_source"):
                results.append(cid)
            if len(results) >= limit:
                break
        return results

    def get_work(self, stage: str, limit: int = 0, crew: str = "",
                 expected_crew_hash: str = "") -> list[int]:
        """Get candidate IDs that are ready for a stage but not yet done.

        Uses STAGE_DEPS to check prerequisites. For eval, also filters out
        rejected tiers. Returns sorted by candidate ID (temporal order).

        If crew is set (for eval stage), checks if that specific crew has
        completed — not just the top-level eval.ok flag. This allows multiple
        crews (e.g. v1-default + v1-opus) to independently evaluate candidates.

        Plan 18 P9 follow-up: when `expected_crew_hash` is non-empty, the
        cached `eval.{crew}.ok` shortcut is honored ONLY if the candidate's
        stored `eval.{crew}.crew_hash` matches the expected hash. This
        invalidates stale `ok` flags after the crew composition changes
        (e.g. a new aggregator agent is added) so newly-introduced agents
        can be discovered as work without an external migration script.
        """
        deps = STAGE_DEPS.get(stage, [])
        results = []
        for cid, state in self._candidates.items():
            if self._is_backed_off(cid):
                continue
            # Already done or failed for this stage?
            stage_data = state.get(stage)
            if stage in ("eval", "screen", "pre-screen") and crew:
                # Crew-aware: check if this specific crew is done
                crew_data = (stage_data or {}).get(crew, {})
                if crew_data.get("ok"):
                    # The ok shortcut is only trustworthy if the crew
                    # composition hasn't changed since it was set. When
                    # the caller passes the current expected crew_hash,
                    # require it to match what's stored on the candidate.
                    # Stored hash empty/missing → treat as stale.
                    if expected_crew_hash:
                        stored = crew_data.get("crew_hash") or ""
                        if stored == expected_crew_hash:
                            continue
                        # mismatch → fall through, queue this candidate
                    else:
                        continue
                # Plan 21: permanent crew-aware failure reasons. Refusal
                # is deterministic for the same content+model, so once
                # both Opus and Sonnet have refused there's nothing to
                # retry. (A crew_hash change naturally re-queues these
                # via the `ok` short-circuit's hash check above — the
                # reason key is dropped on the next successful update.)
                _CREW_PERMANENT_REASONS = ("model_refused",)
                if crew_data.get("reason") in _CREW_PERMANENT_REASONS:
                    continue
                # Exponential backoff for repeated crew-aware failures.
                # Same policy as the non-crew branch below. Without this,
                # candidates whose screen/eval fails (e.g. "Empty model
                # response") get re-queued every tick, burning thousands
                # of dollars in repeated Opus calls.
                if crew_data:
                    fc = crew_data.get("fail_count", 0)
                    if fc > 0:
                        import time as _time
                        last_fail = crew_data.get("last_fail_at", 0)
                        backoff_sec = min(60 * (2 ** (fc - 1)), 86400 * 30)
                        if _time.time() - last_fail < backoff_sec:
                            continue
            else:
                # Permanent failures: never retry these reasons.
                _PERMANENT_REASONS = ("no_source", "protected_pdf", "empty_input", "image_only_pdf")
                if stage_data and (stage_data.get("ok") or stage_data.get("reason") in _PERMANENT_REASONS):
                    continue
                # Exponential backoff for repeated failures on the same
                # stage. Prevents infinite retry storms (e.g.,
                # md_conversion returning empty_output 1800+ times on a
                # bad resume). Each failure doubles the wait time:
                #   fail 1 → retry after 1 min
                #   fail 2 → 2 min
                #   fail 3 → 4 min
                #   fail 5 → 16 min
                #   fail 10 → ~8.5 hours
                #   fail 15 → ~11 days (effectively permanent)
                # The fail_count + last_fail_at are set by stage workers.
                if stage_data:
                    fc = stage_data.get("fail_count", 0)
                    if fc > 0:
                        import time as _time
                        last_fail = stage_data.get("last_fail_at", 0)
                        backoff_sec = min(60 * (2 ** (fc - 1)), 86400 * 30)
                        if _time.time() - last_fail < backoff_sec:
                            continue

            # Check all prerequisites are ok
            ready = True
            for dep in deps:
                dep_data = state.get(dep)
                if dep in ("screen", "pre-screen") and crew:
                    # Crew-aware: check if this crew's screening phase passed
                    crew_screen = (dep_data or {}).get(crew, {})
                    if not crew_screen.get("ok"):
                        ready = False
                        break
                    # Also check tier for rejection
                    if crew_screen.get("tier") in REJECT_TIERS:
                        ready = False
                        break
                else:
                    if not dep_data or not dep_data.get("ok"):
                        ready = False
                        break

            if not ready:
                continue

            # For eval: skip rejected tiers (crew-aware)
            if stage == "eval":
                screen_data = state.get("screen", {})
                if crew:
                    crew_screen = screen_data.get(crew, {})
                    if crew_screen.get("tier") in REJECT_TIERS:
                        continue
                else:
                    # No crew specified — skip global tier check (global state is banned)
                    pass

            results.append(cid)
            if limit and len(results) >= limit:
                break

        results.sort()
        return results

    def allocate_work(self, stage: str, limit: int = 5,
                      work_stage: str | None = None, crew: str = "",
                      expected_crew_hash: str = "") -> list[int]:
        """Allocate a batch of candidates to a worker. No duplicates across workers.

        StateDB tracks which candidates are allocated. Once a worker calls
        update(cid, stage, ok=True), the candidate drops from get_work() and
        is automatically deallocated. If a worker crashes, deallocate_work()
        frees the batch for others.

        Args:
            stage: allocation namespace (e.g. "eval-advocate-education")
            work_stage: which get_work queue to query (default: stage)
            crew: agent crew name for crew-aware eval work
            expected_crew_hash: forwarded to get_work — see its docstring
        """
        ws = work_stage or stage
        now = time.time()
        with self._lock:
            # Collect all currently allocated IDs across all stages
            all_allocated = set()
            for s, allocs in self._allocated.items():
                all_allocated.update(allocs.keys())

            available = self.get_work(
                ws, limit=0, crew=crew,
                expected_crew_hash=expected_crew_hash,
            )
            result = []
            for cid in available:
                if cid in all_allocated:
                    continue
                result.append(cid)
                if len(result) >= limit:
                    break

            # Track allocation with timestamp
            if result:
                if stage not in self._allocated:
                    self._allocated[stage] = {}
                for cid in result:
                    self._allocated[stage][cid] = now
                logger.info("allocate(%s): %d ids [%s..%s]",
                            stage, len(result), result[0], result[-1])

        return result

    def deallocate_work(self, stage: str, ids: list[int]) -> None:
        """Free allocated candidates (after processing or on error)."""
        with self._lock:
            if stage in self._allocated:
                for cid in ids:
                    self._allocated[stage].pop(cid, None)
            logger.debug("deallocate(%s): %d ids", stage, len(ids))

    def expire_stale_allocations(self) -> dict[str, list[int]]:
        """Expire allocations older than TTL. Returns {stage: [expired_cids]}."""
        now = time.time()
        expired = {}
        with self._lock:
            for stage, allocs in self._allocated.items():
                stale = [cid for cid, ts in allocs.items() if now - ts > self.ALLOCATION_TTL]
                if stale:
                    for cid in stale:
                        del allocs[cid]
                    expired[stage] = stale
        if expired:
            total = sum(len(v) for v in expired.values())
            logger.warning("Expired %d stale allocations: %s", total,
                           {s: len(ids) for s, ids in expired.items()})
        return expired

    def get_diagnostics(self) -> dict:
        """Allocation health diagnostics."""
        now = time.time()
        total_allocated = 0
        by_stage = {}
        stale_count = 0
        stale_details = {}
        for stage, allocs in self._allocated.items():
            if not allocs:
                continue
            total_allocated += len(allocs)
            oldest = min(allocs.values()) if allocs else now
            stale = [(cid, round(now - ts)) for cid, ts in allocs.items() if now - ts > 120]
            by_stage[stage] = {
                "allocated": len(allocs),
                "stale": len(stale),
                "oldest_age_s": round(now - oldest),
            }
            if stale:
                stale_count += len(stale)
                stale_details[stage] = [{"cid": cid, "age_s": age} for cid, age in stale[:5]]
        return {
            "total_allocated": total_allocated,
            "allocations_by_stage": by_stage,
            "stale_count": stale_count,
            "stale_allocations": stale_details,
            "ttl_seconds": self.ALLOCATION_TTL,
        }

    def get_errors(self, stage: str | None = None, limit: int = 100) -> list[dict]:
        """Get candidates with errors (ok=False, reason != no_source). Capped at limit."""
        errors = []
        for cid, state in self._candidates.items():
            for sname in (STAGES if stage is None else [stage]):
                s = state.get(sname)
                if isinstance(s, dict) and s.get("ok") is False and s.get("reason") not in ("no_source", None):
                    errors.append({
                        "candidate_id": cid,
                        "stage": sname,
                        "reason": s.get("reason", "unknown"),
                        "at": s.get("at", ""),
                    })
                    if len(errors) >= limit:
                        return errors
        errors.sort(key=lambda e: e.get("at", ""), reverse=True)
        return errors

    def get_status(self) -> dict:
        """Pipeline status from precomputed aggregates. O(1).

        eligible = total - no_source - ineligible - blocked
        remaining = unprocessed (strictly never touched)
        """
        total = len(self._candidates)
        stages = {}
        for sname in STAGES:
            s = self._global.get(sname, {
                "ok": 0, "fail": 0, "ineligible": 0, "blocked": 0,
                "no_source": 0, "unprocessed": 0,
            })
            excluded = s["no_source"] + s["ineligible"] + s["blocked"]
            eligible = total - excluded
            remaining = s["unprocessed"]
            stages[sname] = {
                "total": eligible,
                "done": s["ok"],
                "fail": s["fail"],
                "remaining": remaining,
                "ineligible": s["ineligible"],
                "blocked": s["blocked"],
                "no_source": s["no_source"],
                "message": f"{s['ok']}/{eligible}" + (f", {remaining} remaining" if remaining > 0 else ""),
            }
        # Ranking stage: ranks all evaluated candidates
        rankings_cache = GLIMPSE_DATA_DIR / ".rankings_cache.msgpack"
        eval_done = stages.get("eval", {}).get("done", 0)
        if rankings_cache.exists():
            import msgpack as _mp
            try:
                with open(rankings_cache, "rb") as f:
                    ranked_count = len(_mp.unpackb(f.read(), raw=False))
            except Exception:
                ranked_count = 0
            mtime = rankings_cache.stat().st_mtime
            age_min = round((time.time() - mtime) / 60)
            remaining = max(0, eval_done - ranked_count)
            stages["ranking"] = {
                "total": eval_done, "done": ranked_count, "fail": 0,
                "remaining": remaining,
                "ineligible": 0, "blocked": 0, "no_source": 0,
                "message": f"{ranked_count}/{eval_done}" + (f", {age_min}min ago" if remaining == 0 else ""),
            }
        else:
            stages["ranking"] = {
                "total": eval_done, "done": 0, "fail": 0, "remaining": eval_done,
                "ineligible": 0, "blocked": 0, "no_source": 0,
                "message": f"0/{eval_done}, not yet computed",
            }

        return {"total_candidates": total, "stages": stages}

    def on_change(self, callback) -> None:
        """Register a callback for state changes. fn(candidate_id, stage, state)."""
        self._callbacks.append(callback)

    # Plan 18 P9 cleanup: _propagate_downstream method removed (was a
    # no-op since plan 13). Downstream filtering happens in get_work().

    # Stages where "ok" lives inside crew sub-dicts, not at top level
    CREW_STAGES = {"pre-screen", "screen", "eval"}

    def _recompute_global(self) -> None:
        """Recompute global aggregates from in-memory state.

        Categories (no "pending" — that word is banned):
        - ok: successfully processed
        - fail: attempted and failed
        - ineligible: explicitly skipped (e.g. rejected tier)
        - blocked: upstream failed
        - no_source: no input data
        - unprocessed: never touched (stage_data is None) — genuinely waiting

        For crew-aware stages (pre-screen, screen, eval), "ok" is per-crew:
        we count a candidate as ok if ANY crew sub-dict has ok=True.
        """
        REJECT_TIERS = {"below_average", "flagged"}
        META_KEYS = {"ok", "at", "reason", "tier", "score", "model"}

        def _has_crew_ok(stage_data):
            return any(
                isinstance(v, dict) and v.get("ok")
                for k, v in stage_data.items()
                if k not in META_KEYS
            )

        def _upstream_rejected(cand_state, stage):
            """Check if a candidate is ineligible for this stage due to upstream rejection."""
            # screen requires pre-screen pass
            if stage == "screen":
                ps = cand_state.get("pre-screen", {})
                for k, v in ps.items():
                    if isinstance(v, dict) and k not in META_KEYS:
                        if v.get("tier") in REJECT_TIERS:
                            return True
                return False
            # eval requires screen pass
            if stage == "eval":
                sc = cand_state.get("screen", {})
                for k, v in sc.items():
                    if isinstance(v, dict) and k not in META_KEYS:
                        if v.get("tier") in REJECT_TIERS:
                            return True
                return False
            return False

        stats = {}
        for stage in STAGES:
            ok = 0
            fail = 0
            ineligible = 0
            blocked = 0
            no_source = 0
            unprocessed = 0
            is_crew_stage = stage in self.CREW_STAGES
            for cand_state in self._candidates.values():
                stage_data = cand_state.get(stage)
                if stage_data is None:
                    # Check if upstream rejected → ineligible, not unprocessed
                    if is_crew_stage and _upstream_rejected(cand_state, stage):
                        ineligible += 1
                    else:
                        unprocessed += 1
                elif stage_data.get("reason") == "no_source":
                    no_source += 1
                elif stage_data.get("reason") == "ineligible":
                    ineligible += 1
                elif stage_data.get("reason") == "blocked":
                    blocked += 1
                elif is_crew_stage:
                    if _has_crew_ok(stage_data):
                        ok += 1
                    elif stage_data:
                        fail += 1
                elif stage_data.get("ok"):
                    ok += 1
                else:
                    fail += 1
            stats[stage] = {
                "ok": ok, "fail": fail, "ineligible": ineligible,
                "blocked": blocked, "no_source": no_source, "unprocessed": unprocessed,
            }
        self._global = stats

    # --- Pre-warmed cache for aggregated data ---
    # Updated in background, never expires. Web server reads this, never disk.

    def init_cache(self) -> None:
        """Initialize the cache dict. Called after load()."""
        self._cache = {}
        phases = {}

        t = time.time()
        from src.stage_log import seal_orphans
        orphans = seal_orphans()
        phases["seal_orphans"] = round((time.time() - t) * 1000)
        if orphans:
            logger.info("Sealed %d orphaned log files", orphans)

        t = time.time()
        self.spark_backfill()
        phases["spark_backfill"] = round((time.time() - t) * 1000)

        t = time.time()
        self.refresh_cache()
        phases["refresh_cache"] = round((time.time() - t) * 1000)

        # Merge into warmup_phases if it exists
        if hasattr(self, '_warmup_phases'):
            self._warmup_phases.update(phases)
        else:
            self._warmup_phases = phases
        logger.info("init_cache phases: %s", phases)

    def refresh_cache(self) -> None:
        """Rebuild all cached aggregations from state. Called periodically."""
        from src.stage_log import read_recent
        from src.config import LOGS_DIR
        import json

        # Flush state cache if dirty
        if self._state_dirty:
            self._save_state_cache()
            self._state_dirty.clear()

        # Process any queued active log reads (from cold checkpoints)
        if hasattr(self, '_pending_log_reads') and self._pending_log_reads:
            for dname, info in list(self._pending_log_reads.items()):
                self._read_active_log(dname, info["path"], info["bytes"])
                logger.info("Cold read %s: %s (%d bytes)", dname, info["path"], info["bytes"])
            self._pending_log_reads.clear()

        # Sparklines (from in-memory ring buffer — backfilled from sealed logs on startup,
        # updated live on every /log-checkpoint call)
        self._cache["sparklines"] = self.get_sparklines()

        # Stage details (recent activity from sealed logs + cost from LLM usage)
        stage_details = {}
        for sname in STAGES:
            dname = DISPLAY_NAMES.get(sname, sname)
            recent_raw = read_recent(dname, limit=10)
            recent = [{
                "timestamp": e.get("ts", ""),
                "candidate_id": e.get("cid", ""),
                "latency_ms": e.get("duration_ms", 0),
                "cost": e.get("cost", 0),
                "model": e.get("model", ""),
                "error": e.get("error"),
            } for e in recent_raw]
            stage_details[dname] = {"recent_activity": recent}
        for extra in ["sync", "indexing", "ranking"]:
            recent_raw = read_recent(extra, limit=10)
            recent = [{
                "timestamp": e.get("ts", ""),
                "candidate_id": e.get("cid", ""),
                "latency_ms": e.get("duration_ms", 0),
                "cost": e.get("cost", 0),
                "error": e.get("error"),
            } for e in recent_raw]
            stage_details[extra] = {"recent_activity": recent}

        # For evaluation: merge recent activity from all eval sub-stages
        eval_sub_stages = [s for s in self._spark if s.startswith("eval-")]
        eval_combined = []
        for sub in eval_sub_stages:
            agent_name = sub.replace("eval-", "")
            for e in read_recent(sub, limit=5):
                eval_combined.append({
                    "timestamp": e.get("ts", ""),
                    "candidate_id": e.get("cid", ""),
                    "agent": agent_name,
                    "latency_ms": e.get("duration_ms", 0),
                    "cost": e.get("cost", 0),
                    "model": e.get("model", ""),
                    "error": e.get("error"),
                })
        if eval_combined:
            eval_combined.sort(key=lambda x: x["timestamp"], reverse=True)
            stage_details["evaluation"]["recent_activity"] = eval_combined[:20]

        # Per-stage cost totals from usage logs (authoritative, cached 60s)
        try:
            costs = self.get_costs()
            for step, data in costs.get("per_stage", {}).items():
                if step in stage_details:
                    stage_details[step]["total_calls_all_time"] = data["calls"]
                    stage_details[step]["total_cost_all_time"] = round(data["cost"], 4)
        except Exception:
            pass

        # Recent activity from usage log tail (for AI stages with latency/cost)
        try:
            from datetime import datetime, timezone
            usage_dir = LOGS_DIR / "usage"
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            today_log = usage_dir / f"{today}.jsonl"
            if today_log.exists():
                stage_recent = {}
                with open(today_log, "rb") as f:
                    f.seek(0, 2)
                    size = f.tell()
                    f.seek(max(0, size - 300_000))
                    tail = f.read().decode(errors="replace")
                for line in reversed(tail.splitlines()):
                    try:
                        entry = json.loads(line)
                        step = entry.get("step", "")
                        if not step:
                            continue
                        if step not in stage_recent:
                            stage_recent[step] = []
                        if len(stage_recent[step]) < 10:
                            stage_recent[step].append({
                                "timestamp": entry.get("timestamp", ""),
                                "candidate_id": entry.get("candidate_id", ""),
                                "latency_ms": entry.get("latency_ms", 0),
                                "cost": entry.get("estimated_cost_usd", 0),
                                "error": entry.get("error"),
                            })
                    except Exception:
                        pass
                for step, recent in stage_recent.items():
                    if step in stage_details and recent:
                        stage_details[step]["recent_activity"] = recent
        except Exception:
            pass

        self._cache["stage_details"] = stage_details

        # Perf log (from logs/web/ sealed files)
        perf_entries = []
        try:
            web_log_dir = LOGS_DIR / "web"
            if web_log_dir.exists():
                for f in sorted(web_log_dir.glob("*.jsonl"), reverse=True):
                    try:
                        with open(f, "rb") as fh:
                            fh.seek(0, 2)
                            size = fh.tell()
                            fh.seek(max(0, size - 50_000))
                            tail = fh.read().decode(errors="replace")
                        for line in reversed(tail.splitlines()):
                            try:
                                e = json.loads(line)
                                if e.get("duration_ms", 0) > 100:
                                    perf_entries.append(e)
                                if len(perf_entries) >= 50:
                                    break
                            except Exception:
                                pass
                        if len(perf_entries) >= 50:
                            break
                    except Exception:
                        pass
        except Exception:
            pass
        self._cache["perf"] = perf_entries

        # Experiments
        experiments = []
        try:
            exp_dir = LOGS_DIR / "experiments"
            if exp_dir.exists():
                import yaml as _yaml
                for path in sorted(exp_dir.glob("*.yaml"), reverse=True):
                    try:
                        with open(path) as f:
                            data = _yaml.safe_load(f)
                        for r in data.get("results", []):
                            name = r.get("name", "")
                            if name:
                                r["name"] = " ".join(w[0] + "***" for w in name.split() if w)
                        experiments.append(data)
                    except Exception:
                        pass
        except Exception:
            pass
        self._cache["experiments"] = experiments

        logger.debug("Cache refreshed: %d sparklines, %d stage details, %d perf, %d experiments",
                     len(self._cache.get("sparklines", {})), len(stage_details), len(perf_entries), len(experiments))

    def get_cache(self, key: str):
        """Get a cached value. Always returns data (never None after init)."""
        return self._cache.get(key, {})

    def get_scatter(self, crew: str) -> dict:
        """Read pre-built scatter cache from disk. Written by indexing stage."""
        import msgpack
        cache_file = GLIMPSE_DATA_DIR / "scatter" / crew / "cache.msgpack"
        if not cache_file.exists():
            return {"candidates": [], "axes": [], "total": 0}
        try:
            with open(cache_file, "rb") as f:
                return msgpack.unpackb(f.read(), raw=False)
        except Exception as e:
            logger.warning("Scatter cache read failed for %s: %s", crew, e)
            return {"candidates": [], "axes": [], "total": 0}

    def _save_to_disk(self, candidate_id: int, state: dict) -> None:
        """Persist a candidate's state to YAML with .lock file."""
        if self._is_backed_off(candidate_id):
            return  # don't overwrite disk during backoff
        from src.candidate_paths import state_path
        path = state_path(candidate_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(".yaml.lock")
        try:
            # Acquire lock
            import sys
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            from datetime import datetime, timezone
            lock_info = f"pid={os.getpid()}\ncmd={' '.join(sys.argv)}\ntime={datetime.now(timezone.utc).isoformat()}\n"
            os.write(fd, lock_info.encode())
            os.close(fd)
        except FileExistsError:
            # Check stale (>30s)
            try:
                import time as _time
                if _time.time() - os.path.getmtime(str(lock_path)) > 30:
                    os.unlink(str(lock_path))
            except OSError:
                pass
            lock_path = None  # proceed without lock

        try:
            with open(path, "w") as f:
                yaml.dump(state, f, default_flow_style=False, sort_keys=False)
        except Exception as e:
            logger.error("Failed to save state for %d: %s", candidate_id, e)
        finally:
            if lock_path:
                try:
                    os.unlink(str(lock_path))
                except OSError:
                    pass


# Global singleton
db = StateDB()
