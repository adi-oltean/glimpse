"""Standalone StateDB process.

Single source of truth for all pipeline state. Runs on a unix socket.
All pipeline stages and the web server query this process.

Start:  .venv/bin/python scripts/run_statedb.py
Socket: glimpse-data/.statedb.sock
"""

import json
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from starlette.responses import StreamingResponse

from src.state_db import StateDB, STAGES
from src.config import LOGS_DIR, GLIMPSE_DATA_DIR

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("statedb")

SOCKET_PATH = GLIMPSE_DATA_DIR / ".statedb.sock"

db = StateDB()
app = FastAPI(title="statedb")

# --- Readiness gate ---
_ready = False

@app.middleware("http")
async def readiness_gate(request: Request, call_next):
    if not _ready:
        from starlette.responses import JSONResponse
        return JSONResponse(
            status_code=503,
            content={"ok": False, "error": "StateDB initializing, not ready"},
            headers={"X-StateDB-Epoch": db.epoch},
        )
    response = await call_next(request)
    response.headers["X-StateDB-Epoch"] = db.epoch
    return response

# --- Perf logging middleware ---
_perf_log_path = None

# Latency history: 60 buckets of 10s = 10 min of sparkline data
_bucket_latencies = [[] for _ in range(60)]  # raw latencies per bucket
_latency_bucket_start = time.time()
_requests_per_bucket = [0] * 60
_last_bucket = 0

def _current_bucket():
    elapsed = time.time() - _latency_bucket_start
    return int(elapsed / 10) % 60

def _percentile(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = int(len(s) * p / 100)
    return s[min(idx, len(s) - 1)]

@app.middleware("http")
async def perf_middleware(request: Request, call_next):
    global _last_bucket
    start = time.time()
    response = await call_next(request)
    duration_ms = (time.time() - start) * 1000

    # Track in ring buffer
    bucket = _current_bucket()
    # Clear bucket if we've moved on
    if bucket != _last_bucket:
        _bucket_latencies[bucket] = []
        _requests_per_bucket[bucket] = 0
        _last_bucket = bucket
    _requests_per_bucket[bucket] += 1
    _bucket_latencies[bucket].append(duration_ms)

    if _perf_log_path and duration_ms > 1:
        try:
            with open(_perf_log_path, "a") as f:
                f.write(json.dumps({
                    "ts": time.time(),
                    "endpoint": request.url.path,
                    "duration_ms": round(duration_ms, 1),
                    "status": response.status_code,
                }) + "\n")
        except Exception:
            pass
    if duration_ms > 10:
        logger.warning("SLOW: %s %.0fms", request.url.path, duration_ms)
    return response


_warmup_ms = 0.0  # filled once at startup

@app.on_event("startup")
async def startup():
    global _perf_log_path, _warmup_ms, _ready
    import asyncio
    warmup_start = time.time()
    # Create perf log dir
    log_dir = LOGS_DIR / "statedb"
    log_dir.mkdir(parents=True, exist_ok=True)
    _perf_log_path = log_dir / f"{time.strftime('%Y-%m-%dT%H:%M:%S')}.jsonl"
    logger.info("Perf log: %s", _perf_log_path)

    _warmup_phases = {}

    t = time.time()
    count = db.load()
    _warmup_phases["load_state"] = round((time.time() - t) * 1000)

    t = time.time()
    db.init_cache()
    _warmup_phases["init_cache"] = round((time.time() - t) * 1000)

    _warmup_ms = round((time.time() - warmup_start) * 1000, 1)
    _warmup_phases["total"] = round(_warmup_ms)

    # Merge sub-phases from init_cache into top-level phases
    if hasattr(db, '_warmup_phases'):
        _warmup_phases.update(db._warmup_phases)
    db._warmup_phases = _warmup_phases

    # All warmup complete — now accept queries
    _ready = True
    logger.info("StateDB ready: %d candidates, warmup phases: %s", count, _warmup_phases)

    # Background refresh loop — updates cache in-place every 60s
    async def _refresh_loop():
        while True:
            await asyncio.sleep(60)
            try:
                expired = db.expire_stale_allocations()
                if expired:
                    logger.warning("TTL expiry freed: %s",
                                   {s: len(ids) for s, ids in expired.items()})
                db.discover_new_candidates()
                db.refresh_cache()
            except Exception as e:
                logger.warning("Cache refresh failed: %s", e)
    asyncio.create_task(_refresh_loop())


# --- State endpoints (small request/response) ---

@app.post("/update")
async def update(request: Request):
    """Update a stage for a candidate. Small: {candidate_id, stage, fields}."""
    body = await request.json()
    candidate_id = body.get("candidate_id")
    stage = body.get("stage")
    fields = body.get("fields", {})
    if not candidate_id or not stage:
        raise HTTPException(400, "candidate_id and stage required")
    db.update(int(candidate_id), stage, **fields)
    return {"ok": True}


@app.post("/log-checkpoint")
async def log_checkpoint(request: Request):
    """Stage reports an activity event + active log position.

    Body: {stage, ts, log_path, log_bytes}
    - ts: event timestamp (ring buffer, no file I/O)
    - log_path + log_bytes: stored for restart recovery
    """
    body = await request.json()
    stage = body.get("stage")
    if not stage:
        raise HTTPException(400, "stage required")
    db.log_checkpoint(stage, ts=body.get("ts"),
                      log_path=body.get("log_path"),
                      log_bytes=body.get("log_bytes", 0),
                      cost=body.get("cost", 0.0))
    return {"ok": True}


@app.get("/costs")
async def get_costs():
    """Cost summary: global + per-stage."""
    return db.get_costs()


@app.post("/allocate-work/{stage_name}")
async def allocate_work(stage_name: str, request: Request):
    """Allocate a batch of candidates to a worker. No duplicates across workers.

    Body: {limit, work_stage, crew, expected_crew_hash}
    """
    body = await request.json()
    ids = db.allocate_work(
        stage_name,
        limit=body.get("limit", 5),
        work_stage=body.get("work_stage"),
        crew=body.get("crew", ""),
        expected_crew_hash=body.get("expected_crew_hash", ""),
    )
    return {"stage": stage_name, "ids": ids, "count": len(ids)}


@app.post("/deallocate-work/{stage_name}")
async def deallocate_work(stage_name: str, request: Request):
    """Free allocated candidates (after processing or on error)."""
    body = await request.json()
    db.deallocate_work(stage_name, body.get("ids", []))
    return {"ok": True}


@app.get("/diagnostics")
async def diagnostics():
    """Allocation health + stuck candidate diagnostics."""
    return db.get_diagnostics()


@app.post("/backoff")
async def backoff(request: Request):
    """Exclude candidates from work queues and disk writes.

    Body: {candidate_ids: [int], duration_seconds: int, persistent: bool}
    If persistent=true, survives StateDB restarts via .backoff file.
    """
    body = await request.json()
    count = db.backoff(body.get("candidate_ids", []),
                        body.get("duration_seconds", 300),
                        body.get("persistent", False))
    return {"ok": True, "backed_off": count}


@app.post("/backoff/release")
async def backoff_release(request: Request):
    """Release candidates from backoff and reload from disk.

    Body: {candidate_ids: [int]} or {} for all.
    """
    body = await request.json()
    cids = body.get("candidate_ids")
    count = db.release_backoff(cids)
    return {"ok": True, "released": count}


@app.get("/state/{candidate_id}")
async def get_state(candidate_id: int):
    """Get state for one candidate. Small: ~200 bytes."""
    return db.get(candidate_id)


# --- Aggregates (small response, precomputed O(1)) ---

@app.get("/stats")
async def get_stats():
    """Global aggregates. Small: ~300 bytes."""
    return db.global_stats()


@app.get("/status")
async def get_status():
    """Pipeline status for all stages. Small: ~500 bytes. O(1)."""
    return db.get_status()


@app.get("/stage/{stage_name}")
async def get_stage(stage_name: str):
    """Summary for one stage. Small: ~100 bytes."""
    return db.stage_summary(stage_name)


# --- Work queues (response can be large: list of IDs) ---

@app.get("/work/{stage_name}")
async def get_work(stage_name: str, limit: int = Query(0), crew: str = Query("")):
    """Get candidate IDs ready for a stage. LARGE response: up to N integer IDs."""
    ids = db.get_work(stage_name, limit=limit, crew=crew)
    return {"stage": stage_name, "ids": ids, "count": len(ids)}


# --- Errors (response can be large) ---

@app.get("/errors")
async def get_errors(stage: str | None = Query(None), limit: int = Query(100)):
    """Get error list. LARGE response: up to limit error entries."""
    errors = db.get_errors(stage=stage, limit=limit)
    return {"errors": errors, "total": len(errors)}


# --- Cached aggregations (pre-warmed, refreshed every 60s) ---

@app.get("/sparklines")
async def get_sparklines():
    """Use in-memory activity until the first nonempty cache refresh."""
    return db.get_cache("sparklines") or db.get_sparklines()


@app.get("/stage-detail/{stage_name}")
async def get_stage_detail(stage_name: str):
    """Stage detail (recent activity + cost). Pre-computed."""
    details = db.get_cache("stage_details")
    return details.get(stage_name, {"recent_activity": [], "total_calls_all_time": 0, "total_cost_all_time": 0})


@app.get("/perf")
async def get_perf():
    """Slow web requests. Pre-computed from sealed logs."""
    return {"entries": db.get_cache("perf"), "threshold_ms": 100}


_scatter_json_cache = {}  # {crew: {mode: json_str}}

@app.get("/scatter")
async def get_scatter(mode: str = "fast", crew: str = "v2-default"):
    """Scatter data per crew. Read from scatter/{crew}/cache.msgpack (built by indexer)."""
    import json as _json
    from fastapi.responses import Response

    cache_key = f"{crew}:{mode}"
    if cache_key not in _scatter_json_cache:
        scatter = db.get_scatter(crew)
        if mode == "fast":
            candidates = [{k: v for k, v in c.items() if k != "scores"} for c in scatter.get("candidates", [])]
        elif mode == "scores":
            scores_map = {str(c["id"]): c.get("scores", {}) for c in scatter.get("candidates", []) if c.get("scores")}
            _scatter_json_cache[cache_key] = _json.dumps(scores_map)
            return Response(content=_scatter_json_cache[cache_key], media_type="application/json")
        else:
            candidates = scatter.get("candidates", [])
        _scatter_json_cache[cache_key] = _json.dumps({
            "candidates": candidates,
            "axes": scatter.get("axes", []),
            "total": scatter.get("total", 0),
        })

    return Response(content=_scatter_json_cache[cache_key], media_type="application/json")


@app.get("/experiments")
async def get_experiments():
    """Experiment reports. Pre-computed."""
    return {"experiments": db.get_cache("experiments")}


# --- SSE ---

@app.get("/events")
async def events():
    """SSE stream for real-time updates."""
    import asyncio

    async def stream():
        last = 0.0
        while True:
            current = db._last_update
            if current > last:
                last = current
                gs = db.global_stats()
                data = json.dumps({"stages": gs["stages"], "total": gs["total"]})
                yield f"data: {data}\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(stream(), media_type="text/event-stream")


# --- Health + detailed stats ---

_startup_time = time.time()
_request_stats = {"total": 0, "by_endpoint": {}}
_cache_refresh_count = 0

# Track request stats in perf middleware
_orig_perf = perf_middleware

@app.get("/health")
async def health():
    """Comprehensive StateDB stats for monitoring page."""
    import os, sys

    # Memory
    mem = {}
    try:
        with open(f"/proc/{os.getpid()}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    mem["rss_mb"] = round(int(line.split()[1]) / 1024, 1)
                elif line.startswith("VmSize:"):
                    mem["virt_mb"] = round(int(line.split()[1]) / 1024, 1)
    except Exception:
        pass

    # File descriptors
    try:
        fd_count = len(os.listdir(f"/proc/{os.getpid()}/fd"))
    except Exception:
        fd_count = 0

    # Cache details
    cache_info = {}
    if hasattr(db, '_cache'):
        for key, val in db._cache.items():
            if isinstance(val, list):
                cache_info[key] = {"type": "list", "items": len(val)}
            elif isinstance(val, dict):
                if "candidates" in val:
                    cache_info[key] = {"type": "scatter", "candidates": len(val.get("candidates", [])), "axes": len(val.get("axes", []))}
                else:
                    cache_info[key] = {"type": "dict", "keys": len(val)}
            else:
                cache_info[key] = {"type": type(val).__name__}

    # Perf stats from log
    perf_stats = {"total_requests": 0, "by_endpoint": {}, "p50_ms": 0, "p99_ms": 0}
    latencies = []
    ep_latencies = {}  # endpoint -> [durations]
    if _perf_log_path and Path(_perf_log_path).exists():
        try:
            with open(_perf_log_path, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 100_000))
                tail = f.read().decode(errors="replace")
            for line in tail.splitlines():
                try:
                    e = json.loads(line)
                    perf_stats["total_requests"] += 1
                    ep = e.get("endpoint", "")
                    dur = e.get("duration_ms", 0)
                    if ep not in ep_latencies:
                        ep_latencies[ep] = []
                    ep_latencies[ep].append(dur)
                    latencies.append(dur)
                except Exception:
                    pass
            if latencies:
                latencies.sort()
                n = len(latencies)
                perf_stats["p50_ms"] = round(latencies[n // 2], 1)
                perf_stats["p99_ms"] = round(latencies[int(n * 0.99)], 1)
            for ep, durs in ep_latencies.items():
                perf_stats["by_endpoint"][ep] = {
                    "count": len(durs),
                    "p50_ms": round(_percentile(durs, 50), 1),
                    "p99_ms": round(_percentile(durs, 99), 1),
                }
        except Exception:
            pass

    # Sparkline data: arrange buckets oldest-first from current position
    cur = _current_bucket()
    p50_spark = []
    p99_spark = []
    requests_spark = []
    for i in range(60):
        idx = (cur + 1 + i) % 60
        vals = _bucket_latencies[idx]
        p50_spark.append(round(_percentile(vals, 50), 1))
        p99_spark.append(round(_percentile(vals, 99), 1))
        requests_spark.append(_requests_per_bucket[idx])

    return {
        "ok": True,
        "warmup_ms": _warmup_ms,
        "warmup_phases": getattr(db, '_warmup_phases', {}),
        "uptime_s": round(time.time() - _startup_time, 1),
        "candidates": len(db._candidates),
        "loaded": db._loaded,
        "last_update": db._last_update,
        "memory": mem,
        "file_descriptors": fd_count,
        "cache": cache_info,
        "perf": perf_stats,
        "sparklines": {
            "p50_ms": p50_spark,      # 60 buckets × 10s = 10 min
            "p99_ms": p99_spark,
            "requests": requests_spark,
        },
    }


if __name__ == "__main__":
    # Check if another StateDB is already running on this socket
    if SOCKET_PATH.exists():
        import socket
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(2)
            s.connect(str(SOCKET_PATH))
            s.close()
            # Connection succeeded — another instance is running
            logger.info("StateDB already running on %s, backing off", SOCKET_PATH)
            sys.exit(0)
        except (ConnectionRefusedError, OSError):
            # Socket exists but nobody listening — stale, safe to remove
            logger.info("Removing stale socket %s", SOCKET_PATH)
            SOCKET_PATH.unlink()

    logger.info("Starting StateDB on %s", SOCKET_PATH)
    uvicorn.run(
        app,
        uds=str(SOCKET_PATH),
        log_level="warning",
    )
