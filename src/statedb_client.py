"""Client for the standalone StateDB process.

Used by pipeline stages (to get work + report results) and the web server
(to read status, errors, stats). All communication over unix socket.

Falls back gracefully if StateDB is unavailable.
"""

import logging

import httpx

from src.config import GLIMPSE_DATA_DIR

logger = logging.getLogger(__name__)

SOCKET_PATH = GLIMPSE_DATA_DIR / ".statedb.sock"
_BASE = "http://statedb"

# Epoch tracking: detect StateDB restarts
_known_epoch: str = ""


class StateDBEpochChanged(Exception):
    """StateDB restarted — worker should shut down."""
    pass


def _check_epoch(response: httpx.Response) -> None:
    """Check epoch header. Raise if StateDB restarted."""
    global _known_epoch
    epoch = response.headers.get("X-StateDB-Epoch", "")
    if not epoch:
        return
    if not _known_epoch:
        _known_epoch = epoch
    elif epoch != _known_epoch:
        raise StateDBEpochChanged(
            f"StateDB epoch changed: {_known_epoch} → {epoch}. Worker must restart.")


def _client() -> httpx.Client:
    return httpx.Client(
        transport=httpx.HTTPTransport(uds=str(SOCKET_PATH)),
        timeout=5,
    )


def is_available() -> bool:
    if not SOCKET_PATH.exists():
        return False
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/health")
            return r.status_code == 200
    except Exception:
        return False


# --- State updates (stages call these) ---

def update(candidate_id: int, stage: str, **fields) -> bool:
    """Push a state update. Returns True on success."""
    try:
        with _client() as c:
            r = c.post(f"{_BASE}/update", json={
                "candidate_id": candidate_id,
                "stage": stage,
                "fields": fields,
            })
            _check_epoch(r)
            return r.status_code == 200
    except StateDBEpochChanged:
        raise
    except Exception:
        return False


def log_checkpoint(stage: str, ts: str | None = None,
                   log_path: str | None = None, log_bytes: int = 0,
                   cost: float = 0.0) -> bool:
    """Report a stage activity event + log position + cost for sparklines."""
    try:
        payload = {"stage": stage}
        if ts:
            payload["ts"] = ts
        if log_path:
            payload["log_path"] = log_path
            payload["log_bytes"] = log_bytes
        if cost > 0:
            payload["cost"] = cost
        with _client() as c:
            r = c.post(f"{_BASE}/log-checkpoint", json=payload)
            return r.status_code == 200
    except Exception:
        return False


def allocate_work(stage: str, limit: int = 5, work_stage: str | None = None,
                  crew: str = "", expected_crew_hash: str = "") -> list[int]:
    """Get a batch of candidates allocated exclusively to this worker.

    `expected_crew_hash`, when set, makes the cached `eval.{crew}.ok`
    shortcut respect crew composition changes (plan 18 P9 follow-up).
    See `state_db.get_work` for the full semantics.
    """
    try:
        payload = {"limit": limit}
        if work_stage:
            payload["work_stage"] = work_stage
        if crew:
            payload["crew"] = crew
        if expected_crew_hash:
            payload["expected_crew_hash"] = expected_crew_hash
        with _client() as c:
            r = c.post(f"{_BASE}/allocate-work/{stage}", json=payload)
            _check_epoch(r)
            if r.status_code == 200:
                return r.json().get("ids", [])
    except Exception:
        pass
    return []


def deallocate_work(stage: str, ids: list[int]) -> bool:
    """Free allocated candidates after processing."""
    try:
        with _client() as c:
            r = c.post(f"{_BASE}/deallocate-work/{stage}", json={"ids": ids})
            return r.status_code == 200
    except Exception:
        return False


def backoff(candidate_ids: list[int], duration_seconds: int = 300,
            persistent: bool = False) -> bool:
    """Exclude candidates from work queues and disk writes."""
    try:
        with _client() as c:
            r = c.post(f"{_BASE}/backoff",
                        json={"candidate_ids": candidate_ids,
                              "duration_seconds": duration_seconds,
                              "persistent": persistent})
            return r.status_code == 200
    except Exception:
        return False


def release_backoff(candidate_ids: list[int] | None = None) -> bool:
    """Release candidates from backoff and reload from disk."""
    try:
        with _client() as c:
            r = c.post(f"{_BASE}/backoff/release",
                        json={"candidate_ids": candidate_ids} if candidate_ids else {})
            return r.status_code == 200
    except Exception:
        return False


def get_diagnostics() -> dict:
    """Allocation health diagnostics."""
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/diagnostics")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {}


def get_work(stage: str, limit: int = 0, crew: str = "") -> list[int]:
    """Get candidate IDs ready for a stage."""
    try:
        params = {}
        if limit: params["limit"] = limit
        if crew: params["crew"] = crew
        with _client() as c:
            r = c.get(f"{_BASE}/work/{stage}", params=params)
            _check_epoch(r)
            if r.status_code == 200:
                return r.json().get("ids", [])
    except StateDBEpochChanged:
        raise
    except Exception:
        pass
    return []


# --- Reads (web server + stages call these) ---

def get_state(candidate_id: int) -> dict:
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/state/{candidate_id}")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {}


def global_stats() -> dict:
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/stats")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {"total": 0, "stages": {}, "last_update": 0}


def get_status() -> dict:
    """Get pipeline status (per-stage done/remaining). O(1) in StateDB."""
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/status")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {"total_candidates": 0, "stages": {}}


def get_errors(stage: str | None = None, limit: int = 100) -> dict:
    try:
        params = {"limit": limit}
        if stage:
            params["stage"] = stage
        with _client() as c:
            r = c.get(f"{_BASE}/errors", params=params)
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {"errors": [], "total": 0}


def stage_summary(stage: str) -> dict:
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/stage/{stage}")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {"ok": 0, "fail": 0, "pending": 0}


def health() -> dict:
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/health")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {"ok": False}


# --- Cached aggregations (pre-warmed in StateDB) ---

def get_sparklines() -> dict:
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/sparklines")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {}


def get_stage_detail(stage_name: str) -> dict:
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/stage-detail/{stage_name}")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {"recent_activity": []}


def get_perf() -> dict:
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/perf")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {"entries": [], "threshold_ms": 100}


def get_scatter() -> dict:
    """Scatter data. LARGE response from StateDB cache."""
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/scatter", timeout=10)
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {"candidates": [], "axes": [], "total": 0}


def get_experiments() -> dict:
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/experiments")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {"experiments": []}
