"""Glimpse -- Candidate Discovery and Evaluation System."""

import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

import yaml
import asyncio
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles

from src.config import CANDIDATES_DIR, LOGS_DIR, PROJECT_ROOT, GLIMPSE_CONFIGS_DIR, DEMO_MODE, load_job_configs
from src.candidate_paths import evaluations_dir as _evaluations_dir, get_resume_text as _get_resume_text_by_id, cv_path
from src.models.candidate import Candidate, load_candidate_yaml
# perf_log removed — web perf logging now in middleware + logs/web/
from src.agent_crews import list_agent_crews, load_agent_crew
from src.preferences import add_signal, load_preferences, delete_signal
from src.annotations import (
    add_annotation, load_annotations, delete_annotation,
)
from src.agent_feedback import (
    set_dimension_feedback, set_overall_feedback,
    load_all_feedback_for_candidate, delete_feedback,
)
from src.search.indexer import _build_job_category_map
from src.search.typesense_client import ensure_collection, get_typesense_client

logger = logging.getLogger(__name__)

FRONTEND_DIR = PROJECT_ROOT / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.ts_client = get_typesense_client()
    app.state.ts_ready = False
    app.state.job_configs = load_job_configs()
    app.state.job_category_map = _build_job_category_map(app.state.job_configs)
    # Try to connect to Typesense, but don't block if it's busy
    try:
        ensure_collection(app.state.ts_client)
        app.state.ts_ready = True
    except Exception as e:
        logger.warning("Typesense not ready at startup (may be indexing): %s", e)
    # Check StateDB process is reachable
    from src.statedb_client import is_available as _statedb_ok
    statedb_ready = _statedb_ok()
    logger.info("Glimpse API started (typesense_ready=%s, statedb=%s)", app.state.ts_ready, statedb_ready)

    # No local caches — everything from StateDB (pre-warmed there)
    yield


from fastapi.middleware.gzip import GZipMiddleware

app = FastAPI(
    title="Glimpse",
    description="Candidate discovery and evaluation system",
    lifespan=lifespan,
)

# GZip compression — ~90% reduction for JSON responses
app.add_middleware(GZipMiddleware, minimum_size=1000)

# StateDB readiness — check once at startup, cache result
_statedb_ok = False

@app.middleware("http")
async def statedb_check(request: Request, call_next):
    global _statedb_ok
    if DEMO_MODE and request.method == "POST" and request.url.path.rstrip("/").split("/")[-1] in {
        "reject", "unreject", "advance"
    }:
        return JSONResponse(status_code=403, content={"detail": "Greenhouse is disabled in the demo"})
    if not _statedb_ok and request.url.path.startswith("/api/") and request.url.path != "/api/health":
        from src.statedb_client import is_available
        _statedb_ok = is_available()
        if not _statedb_ok:
            return JSONResponse(
                status_code=503,
                content={"detail": "StateDB is initializing. Please wait ~30 seconds and refresh."},
            )
    return await call_next(request)

# Performance logging middleware — logs to logs/web/<timestamp>.jsonl
_web_perf_log = None

@app.middleware("http")
async def perf_middleware(request: Request, call_next):
    global _web_perf_log
    if not request.url.path.startswith("/api/"):
        return await call_next(request)
    start = time.time()
    response = await call_next(request)
    duration_ms = (time.time() - start) * 1000

    # Log every API request to sealed-log format
    if _web_perf_log is None:
        from pathlib import Path
        log_dir = LOGS_DIR / "web"
        log_dir.mkdir(parents=True, exist_ok=True)
        _web_perf_log = log_dir / f"{time.strftime('%Y-%m-%dT%H:%M:%S')}.jsonl"
    # Extract source page from Referer header
    referer = request.headers.get("referer", "")
    source = ""
    if referer:
        from urllib.parse import urlparse
        path = urlparse(referer).path
        if path == "/": source = "main"
        elif path == "/status": source = "status"
        elif path == "/perf": source = "perf"
        elif path.startswith("/candidate/"): source = "detail"
        elif path.startswith("/stage-log"): source = "stage-log"
        else: source = path.strip("/")[:20]

    try:
        with open(_web_perf_log, "a") as f:
            f.write(json.dumps({
                "ts": time.time() * 1000,
                "endpoint": request.url.path,
                "duration_ms": round(duration_ms, 1),
                "status": response.status_code,
                "source": source,
            }) + "\n")
    except Exception:
        pass

    if duration_ms > 100:
        logger.warning("SLOW API: %s %.0fms", request.url.path, duration_ms)
    return response


# Serve static files
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR / "static")), name="static")

# Server-start timestamp used as a global cache-busting version for the
# bundled JS files. Every service restart invalidates browser caches so
# users always get the deployed code without manual hard-refresh.
import time as _time
_BUILD_VERSION = str(int(_time.time()))


def _index_html_with_cache_bust() -> Response:
    """Serve index.html with ?v=<build> appended to /static/*.js refs.

    no-store on the HTML itself so the browser re-fetches index every
    visit, picks up the new ?v= params, and re-fetches stale JS.
    """
    import re
    html = (FRONTEND_DIR / "index.html").read_text()
    if DEMO_MODE:
        html = html.replace("<body>", '<body data-demo="true">').replace(
            "<small>Candidates</small>", "<small>Synthetic demo</small>")
    html = re.sub(
        r'src="/static/([^"?]+\.js)"',
        rf'src="/static/\1?v={_BUILD_VERSION}"',
        html,
    )
    return Response(
        content=html,
        media_type="text/html",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@app.get("/")
async def serve_frontend():
    return _index_html_with_cache_bust()


@app.get("/candidate/{candidate_id}")
async def serve_frontend_detail(candidate_id: int):
    return _index_html_with_cache_bust()


@app.get("/status")
async def serve_status_page():
    return FileResponse(str(FRONTEND_DIR / "status.html"))


@app.get("/perf")
async def serve_perf_page():
    return FileResponse(str(FRONTEND_DIR / "perf.html"))


@app.get("/costs")
async def serve_costs_page():
    return FileResponse(str(FRONTEND_DIR / "costs.html"))

@app.get("/stuck")
async def serve_stuck_page():
    return FileResponse(str(FRONTEND_DIR / "stuck.html"))


@app.get("/api/stuck")
async def get_stuck_candidates():
    """Candidates with repeated stage failures.

    Reads from stage log files (last 7 days). Counts failures per
    candidate per stage. No StateDB calls, no file scanning.
    Cached for 60s.
    """
    import time as _time
    from collections import defaultdict
    from pathlib import Path

    now = _time.time()
    cache = getattr(get_stuck_candidates, '_cache', None)
    if cache and now - cache['at'] < 60:
        return cache['data']

    stage_log_dir = LOGS_DIR / "stages"
    cutoff_days = 7
    cutoff_ts = now - cutoff_days * 86400

    # {(cid, stage): {count, last_error, last_ts}}
    failures = defaultdict(lambda: {"count": 0, "last_error": "", "last_ts": ""})

    for stage_dir in stage_log_dir.iterdir():
        if not stage_dir.is_dir():
            continue
        stage = stage_dir.name
        # Only check last few log files per stage (sorted by name = by time)
        log_files = sorted(stage_dir.glob("*.jsonl"))[-10:]
        for lf in log_files:
            try:
                with open(lf) as f:
                    for line in f:
                        if '"ok": false' not in line:
                            continue
                        try:
                            e = json.loads(line)
                        except Exception:
                            continue
                        if e.get("ok") is not False:
                            continue
                        ts = e.get("ts", "")
                        cid = e.get("cid") or e.get("candidate_id")
                        if not cid:
                            continue
                        # Skip old entries
                        try:
                            from datetime import datetime, timezone
                            dt = datetime.fromisoformat(ts)
                            if dt.timestamp() < cutoff_ts:
                                continue
                        except Exception:
                            pass
                        key = (cid, stage)
                        failures[key]["count"] += 1
                        failures[key]["last_error"] = e.get("error", "")[:60]
                        failures[key]["last_ts"] = ts
            except Exception:
                continue

    # Root cause analysis helper
    from src.candidate_paths import cv_path as _cv_path, resume_txt_path as _txt_path

    def _root_cause(cid, stage):
        if stage not in ("txt", "text_extraction"):
            return ""
        pdf = _cv_path(cid)
        txt = _txt_path(cid)
        if not pdf.exists():
            return "No PDF file — resume download from Greenhouse may have failed"
        if txt.exists():
            content = txt.read_text()[:500].lower()
            if "protected" in content or "encrypted" in content:
                return "DRM-protected PDF — text extractor can't read it"
            if len(content.strip()) < 20:
                return "Image-only PDF (scanned) — no text layer for extraction"
        # PDF exists but no txt → extraction tool failure
        size_kb = pdf.stat().st_size // 1024
        return f"PDF exists ({size_kb}KB) but extraction produced no output — likely Docker permissions issue"

    stuck = []
    for (cid, stage), info in failures.items():
        if info["count"] < 2:
            continue
        stuck.append({
            "cid": cid,
            "stage": stage,
            "fail_count": info["count"],
            "reason": info["last_error"],
            "root_cause": _root_cause(cid, stage),
            "last_failure": info["last_ts"],
            "greenhouse_url": f"https://app8.greenhouse.io/people/{cid}",
            "candidate_url": f"/candidate/{cid}",
        })

    stuck.sort(key=lambda x: (-x["fail_count"], x["stage"]))
    result = {"stuck": stuck, "total": len(stuck)}
    get_stuck_candidates._cache = {"at": now, "data": result}
    return result


@app.get("/statedb")
async def serve_statedb_page():
    return FileResponse(str(FRONTEND_DIR / "statedb.html"))


@app.get("/api/statedb-health")
async def statedb_health():
    """StateDB health + memory + perf stats. For monitoring."""
    from src.statedb_client import health as _health
    return _health()


@app.get("/api/costs")
async def get_costs():
    """Cost summary from StateDB: global + per-stage."""
    from src.statedb_client import _client, _BASE
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/costs")
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return {"total_cost": 0, "total_calls": 0, "per_stage": {}}


@app.get("/api/diagnostics")
async def get_diagnostics():
    """Worker health diagnostics from StateDB."""
    from src.statedb_client import get_diagnostics as _get_diagnostics
    return _get_diagnostics()


@app.get("/stage-log")
async def serve_stage_log_page():
    return FileResponse(str(FRONTEND_DIR / "stage-log.html"))


@app.get("/api/stage-log/{stage_name}")
async def get_stage_log(
    stage_name: str,
    date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    page: int = Query(1, ge=1),
    per_page: int = Query(100, ge=1, le=500),
):
    """Get log entries for a pipeline stage (LLM usage + activity log)."""
    from src.llm import USAGE_DIR
    from src.stage_log import STAGE_LOG_DIR
    from datetime import datetime, timezone, timedelta

    entries = []
    now = datetime.now(timezone.utc)

    # LLM usage logs (for AI stages: md_conversion, enrichment, screening, evaluation)
    if date:
        dates = [date]
    else:
        dates = [(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(3)]

    for day in dates:
        log_path = USAGE_DIR / f"{day}.jsonl"
        if not log_path.exists():
            continue
        with open(log_path) as f:
            for line in f:
                try:
                    entry = json.loads(line)
                    if entry.get("step") == stage_name:
                        entries.append({
                            "timestamp": entry.get("timestamp", ""),
                            "candidate_id": entry.get("candidate_id", ""),
                            "model": entry.get("model", ""),
                            "latency_ms": entry.get("latency_ms", 0),
                            "input_tokens": entry.get("input_tokens", 0),
                            "output_tokens": entry.get("output_tokens", 0),
                            "cost": entry.get("estimated_cost_usd", 0),
                            "error": entry.get("error"),
                        })
                except Exception:
                    pass

    # Completed stage logs live under one directory per stage. Prefer usage
    # records for model calls, and fall back to the legacy flat layout below.
    if not entries and stage_name.replace("-", "").replace("_", "").isalnum():
        stage_dir = STAGE_LOG_DIR / stage_name
        for path in (f for day in dates for f in stage_dir.glob(f"{day}T*_sealed.jsonl")):
            with path.open() as stream:
                for line in stream:
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(record, dict) or "ts" not in record:
                        continue
                    entries.append({
                        "timestamp": record["ts"], "candidate_id": record.get("cid", ""),
                        "latency_ms": record.get("duration_ms", 0), "model": record.get("model", ""),
                        "input_tokens": 0, "output_tokens": 0, "cost": record.get("cost", 0),
                        "error": record.get("error"),
                    })

    stage_log_path = STAGE_LOG_DIR / f"{stage_name}.jsonl"
    if stage_log_path.exists() and not entries:
        # Only use activity log if no LLM entries (avoid duplicates for AI stages)
        try:
            with open(stage_log_path) as f:
                for line in f:
                    try:
                        entry = json.loads(line)
                        entries.append({
                            "timestamp": entry.get("ts", ""),
                            "candidate_id": entry.get("cid", ""),
                            "model": "",
                            "latency_ms": 0,
                            "input_tokens": 0,
                            "output_tokens": 0,
                            "cost": 0,
                            "error": entry.get("msg") if not entry.get("ok") else None,
                        })
                    except Exception:
                        pass
        except Exception:
            pass

    # Sort by timestamp desc, paginate server-side
    entries.sort(key=lambda e: e.get("timestamp", ""), reverse=True)
    total = len(entries)
    start = (page - 1) * per_page
    page_entries = entries[start:start + per_page]

    return {
        "stage": stage_name,
        "entries": page_entries,
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": (total + per_page - 1) // per_page,
        "dates_scanned": dates,
    }


@app.get("/api/perf")
async def get_perf_log():
    """Proxy to StateDB cached perf data."""
    from src.statedb_client import get_perf
    return get_perf()


@app.get("/api/events")
async def status_events():
    """SSE stream — polls StateDB process for updates."""
    from src.statedb_client import global_stats

    async def event_stream():
        last_total = -1
        while True:
            gs = global_stats()
            total = gs.get("total", 0)
            if total != last_total or gs.get("last_update", 0) > 0:
                last_total = total
                data = json.dumps({"stages": gs.get("stages", {}), "total": total})
                yield f"data: {data}\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/status")
async def status():
    """System status — thin proxy to StateDB + Typesense check + sparklines."""
    from src.statedb_client import get_status as _statedb_status
    from src.stage_log import read_sparkline

    ts_ok = False
    ts_docs = 0
    try:
        from src.search.typesense_client import collection_name as _coll_name
        info = app.state.ts_client.collections[_coll_name("v2-default")].retrieve()
        ts_ok = True
        ts_docs = info.get("num_documents", 0)
        app.state.ts_ready = True
    except Exception:
        pass

    # Status from StateDB (O(1), instant)
    computed = _statedb_status()

    # Build pipeline dict matching frontend format
    pipeline = {}
    stage_names = ["txt", "md", "enrich", "pre-screen", "screen", "eval", "ranking"]
    display_names = {"txt": "text_extraction", "md": "md_conversion", "enrich": "enrichment",
                     "pre-screen": "pre-screen", "screen": "screening", "eval": "evaluation"}
    for sname in stage_names:
        s = computed.get("stages", {}).get(sname, {})
        dname = display_names.get(sname, sname)
        total = s.get("total", 0)
        done = s.get("done", 0)
        pct = round(done / total * 100) if total > 0 else 0
        pipeline[dname] = {
            "name": dname,
            "state": "running" if s.get("remaining", 0) > 0 else "completed",
            "total_items": total,
            "processed_items": done,
            "failed_items": s.get("fail", 0),
            "remaining": s.get("remaining", 0),
            "ineligible": s.get("ineligible", 0),
            "blocked": s.get("blocked", 0),
            "progress": pct,
            "message": s.get("message", ""),
            "current_item": "",
            "started_at": None,
            "completed_at": None,
            "last_error": None,
        }
    # Add sync + indexing (always done)
    total_c = computed.get("total_candidates", 0)
    pipeline["sync"] = {
        "name": "sync", "state": "completed", "total_items": total_c,
        "processed_items": total_c, "failed_items": 0, "progress": 100,
        "message": f"{total_c} candidates synced", "current_item": "",
        "started_at": None, "completed_at": None, "last_error": None,
    }
    pipeline["indexing"] = {
        "name": "indexing", "state": "completed", "total_items": total_c,
        "processed_items": total_c, "failed_items": 0, "progress": 100,
        "message": f"{total_c} indexed", "current_item": "",
        "started_at": None, "completed_at": None, "last_error": None,
    }

    # Sparklines from StateDB cache (pre-warmed)
    from src.statedb_client import get_sparklines
    sparklines = get_sparklines()

    return {
        "typesense_ready": ts_ok,
        "typesense_documents": ts_docs,
        "total_candidates": total_c,
        "stages": {},
        "pipeline": pipeline,
        "sparklines": sparklines,
        "last_updated": time.time(),
    }


def _check_typesense(crew: str = "v2-default"):
    """Check Typesense and lazy-init per-crew collection."""
    if not app.state.ts_ready:
        try:
            ensure_collection(app.state.ts_client, crew=crew)
            app.state.ts_ready = True
        except Exception:
            raise HTTPException(
                status_code=503,
                detail="Search engine is indexing data. This may take a few minutes. Please refresh shortly."
            )


@app.get("/api/candidates")
async def list_candidates(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    status: str | None = Query(None),
    job_category: str | None = Query(None),
    tier: str | None = Query(None),
    crew: str = Query("v2-default", description="Crew for tier filtering"),
    filter_by: str | None = Query(None, description="Additional Typesense filter_by"),
    sort_by: str = Query("applied_at:desc"),
):
    """List candidates with optional filtering."""
    _check_typesense()
    filters = []
    if status:
        filters.append(f"status:[{status}]")
    if job_category:
        filters.append(f"job_categories:[{job_category}]")
    if tier:
        filters.append(f"screen_tier:={tier}")
    if filter_by:
        filters.append(filter_by)

    filter_by_str = " && ".join(filters) if filters else ""

    try:
        from src.search.typesense_client import collection_name as _coll_name
        result = app.state.ts_client.collections[_coll_name(crew)].documents.search(
            {
                "q": "*",
                "filter_by": filter_by_str,
                "sort_by": sort_by,
                "page": page,
                "per_page": per_page,
                "exclude_fields": "resume_text",
            }
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Search failed: {e}")

    hits = [hit["document"] for hit in result.get("hits", [])]
    return {
        "candidates": hits,
        "total": result.get("found", 0),
        "page": page,
        "per_page": per_page,
    }


@app.get("/api/candidates/{candidate_id}")
async def get_candidate(candidate_id: int):
    """Get full candidate detail from YAML."""
    from src.candidate_paths import profile_path
    yaml_path = profile_path(candidate_id)
    if not yaml_path.exists():
        raise HTTPException(status_code=404, detail="Candidate not found")

    try:
        candidate = load_candidate_yaml(yaml_path)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load candidate: {e}")

    return candidate.model_dump(mode="json")


def _log_gh_action(action: str, candidate_id: int, application_id: int, result: str = "ok", error: str = ""):
    """Log all Greenhouse write operations (global YAML + JSONL)."""
    import json, yaml as _yaml
    from datetime import datetime, timezone
    log_dir = LOGS_DIR
    log_dir.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "candidate_id": candidate_id,
        "application_id": application_id,
        "result": result,
    }
    if error:
        entry["error"] = error
    # YAML (human-readable)
    with open(log_dir / "greenhouse_actions.yaml", "a") as f:
        f.write("- " + _yaml.dump(entry, default_flow_style=True).strip() + "\n")
    # JSONL (machine-readable)
    with open(log_dir / "greenhouse_actions.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")


@app.post("/api/candidates/{candidate_id}/reject")
async def reject_candidate(candidate_id: int):
    """Reject candidate's most recent application in Greenhouse."""
    from src.greenhouse.auth import GreenhouseAuth
    from src.greenhouse.client import GreenhouseClient
    from src.models.candidate import load_candidate_yaml
    from src.candidate_paths import profile_path

    pp = profile_path(candidate_id)
    if not pp.exists():
        raise HTTPException(status_code=404, detail="Candidate not found")
    candidate = load_candidate_yaml(pp)
    if not candidate.applications:
        raise HTTPException(status_code=400, detail="No applications found")

    # Reject most recent application
    app_to_reject = candidate.applications[-1]
    try:
        from src.config import get_greenhouse_config
        gh = get_greenhouse_config()
        auth = GreenhouseAuth(client_id=gh.client_id, client_secret=gh.client_secret, auth_url=gh.auth_url)
        client = GreenhouseClient(auth, base_url=gh.api_base_url)
        result = await (
            client.reject_application(app_to_reject.id)
        )
        _log_gh_action("reject", candidate_id, app_to_reject.id)
        # Update StateDB so UI reflects rejection immediately (don't wait for GH sync)
        from src.statedb_client import update as _statedb_update
        _statedb_update(candidate_id, "gh", rejected_by_ui=True, is_rejected_all=True)
        return {"ok": True, "application_id": app_to_reject.id, "rejected": True}
    except Exception as e:
        _log_gh_action("reject", candidate_id, app_to_reject.id, result="error", error=str(e)[:200])
        raise HTTPException(status_code=500, detail=f"Greenhouse reject failed: {e}")


@app.post("/api/candidates/{candidate_id}/unreject")
async def unreject_candidate(candidate_id: int):
    """Unreject candidate's most recent application in Greenhouse."""
    from src.greenhouse.auth import GreenhouseAuth
    from src.greenhouse.client import GreenhouseClient
    from src.models.candidate import load_candidate_yaml
    from src.candidate_paths import profile_path

    pp = profile_path(candidate_id)
    if not pp.exists():
        raise HTTPException(status_code=404, detail="Candidate not found")
    candidate = load_candidate_yaml(pp)
    if not candidate.applications:
        raise HTTPException(status_code=400, detail="No applications found")

    app_to_unreject = candidate.applications[-1]
    try:
        from src.config import get_greenhouse_config
        gh = get_greenhouse_config()
        auth = GreenhouseAuth(client_id=gh.client_id, client_secret=gh.client_secret, auth_url=gh.auth_url)
        client = GreenhouseClient(auth, base_url=gh.api_base_url)
        result = await (
            client.unreject_application(app_to_unreject.id)
        )
        _log_gh_action("unreject", candidate_id, app_to_unreject.id)
        from src.statedb_client import update as _statedb_update
        _statedb_update(candidate_id, "gh", rejected_by_ui=False, is_rejected_all=False)
        return {"ok": True, "application_id": app_to_unreject.id, "rejected": False}
    except Exception as e:
        _log_gh_action("unreject", candidate_id, app_to_unreject.id, result="error", error=str(e)[:200])
        raise HTTPException(status_code=500, detail=f"Greenhouse unreject failed: {e}")


@app.post("/api/candidates/{candidate_id}/advance")
async def advance_candidate(candidate_id: int):
    """Advance candidate's most recent application to next stage in Greenhouse."""
    from src.greenhouse.auth import GreenhouseAuth
    from src.greenhouse.client import GreenhouseClient
    from src.models.candidate import load_candidate_yaml
    from src.candidate_paths import profile_path

    pp = profile_path(candidate_id)
    if not pp.exists():
        raise HTTPException(status_code=404, detail="Candidate not found")
    candidate = load_candidate_yaml(pp)
    if not candidate.applications:
        raise HTTPException(status_code=400, detail="No applications found")

    app_to_advance = candidate.applications[-1]
    try:
        from src.config import get_greenhouse_config
        gh = get_greenhouse_config()
        auth = GreenhouseAuth(client_id=gh.client_id, client_secret=gh.client_secret, auth_url=gh.auth_url)
        client = GreenhouseClient(auth, base_url=gh.api_base_url)
        result = await (
            client.advance_application(app_to_advance.id)
        )
        _log_gh_action("advance", candidate_id, app_to_advance.id)
        return {"ok": True, "application_id": app_to_advance.id, "result": result}
    except Exception as e:
        _log_gh_action("advance", candidate_id, app_to_advance.id, result="error", error=str(e)[:200])
        raise HTTPException(status_code=500, detail=f"Greenhouse advance failed: {e}")


@app.get("/api/candidates/{candidate_id}/pipeline-state")
async def get_candidate_pipeline_state(
    candidate_id: int,
    crew: str = Query("v2-default", description="Crew name for crew-aware stages"),
):
    """Get per-candidate pipeline state. Reads from StateDB, not disk.
    Crew-aware stages (pre-screen, screen, eval) only return the specified crew's data."""
    from src.statedb_client import get_state as _get_state

    state = _get_state(candidate_id) or {}

    # GH application info
    gh = state.get("gh", {})
    gh_apps = gh.get("applications", [])
    applied_at = None
    for a in gh_apps:
        ts = a.get("applied_at")
        if ts and (applied_at is None or ts < applied_at):
            applied_at = ts

    meta = {
        "applied_at": applied_at or "",
        "is_active": gh.get("is_active"),
        "is_rejected_all": gh.get("is_rejected_all"),
    }

    # Build stage info — crew-aware stages use only the specified crew
    stages = {}
    _CREW_STAGES = {"pre-screen", "screen", "eval"}
    _META_KEYS = {"ok", "at", "reason", "tier", "score", "model"}

    def _agent_info(prov):
        info = {
            "overall_score": prov.get("overall_score"),
            "scores": prov.get("scores", {}),
            "justifications": prov.get("justifications", {}),
            "brief": prov.get("brief", ""),
            "key_strengths": prov.get("key_strengths", []),
            "red_flags": prov.get("red_flags", []),
            "model": prov.get("model", ""),
            "at": prov.get("at", ""),
            "config_hash": prov.get("config_hash", ""),
        }
        # Plan 19 LLM judge: surface the additive fields when present.
        # Readers that don't know about them (the legacy weighted_average
        # path, the frontend before phase 5) ignore them. The judge's
        # `confidences` is a {fit, trust, hardworking, smart} dict with
        # values in [0, 1]; `evidence` is a list of citation objects;
        # `judge_version` is the explicit major.minor from the agent
        # yaml (separate from the implicit config_hash).
        if "confidences" in prov:
            info["confidences"] = prov.get("confidences", {})
        if "evidence" in prov:
            info["evidence"] = prov.get("evidence", [])
        if "judge_version" in prov:
            info["judge_version"] = prov.get("judge_version", "")
        if "defaulted_confidences" in prov:
            info["defaulted_confidences"] = prov.get("defaulted_confidences", [])
        # Detector-specific fields (plan 17)
        if "detected" in prov:
            info["detected"] = prov.get("detected")
            info["detection_reason"] = prov.get("reason", "")
            info["detection_confidence"] = prov.get("confidence", "")
        return info

    for stage in ["txt", "md", "enrich", "pre-screen", "screen", "eval"]:
        data = state.get(stage)
        if data is None:
            stages[stage] = {"status": "pending"}
            continue

        if stage in _CREW_STAGES:
            # Only use the specified crew's data
            crew_data = data.get(crew, {})
            if not crew_data:
                stages[stage] = {"status": "pending"}
                continue
            if crew_data.get("ok"):
                info = {"status": "ok", "crew": crew}
                info["tier"] = crew_data.get("tier", "")
                info["score"] = crew_data.get("score")
                info["at"] = crew_data.get("at", "")
                agents = crew_data.get("agents", {})
                info["agents_done"] = len(agents)
                info["agents"] = {name: _agent_info(prov) for name, prov in agents.items()}
                stages[stage] = info
            elif crew_data.get("agents"):
                # Has agents but not yet finalized
                agents = crew_data.get("agents", {})
                stages[stage] = {
                    "status": "in_progress", "crew": crew,
                    "agents_done": len(agents),
                    "agents": {name: _agent_info(prov) for name, prov in agents.items()},
                }
            else:
                stages[stage] = {"status": "pending"}
        elif data.get("ok"):
            info = {"status": "ok", "at": data.get("at", "")}
            if stage in ("txt", "md"):
                info["hash"] = data.get("hash", "")
            stages[stage] = info
        elif data.get("reason"):
            stages[stage] = {"status": data.get("reason", "fail"), "at": data.get("at", ""),
                             "detail": data.get("detail", "")}
        else:
            stages[stage] = {"status": "fail", "at": data.get("at", "")}

    return {"meta": meta, "stages": stages, "crew": crew}


@app.get("/api/candidates/{candidate_id}/resume")
async def get_candidate_resume(candidate_id: int):
    """Get extracted resume text for a candidate."""
    from src.candidate_paths import profile_path, resume_txt_path
    yaml_path = profile_path(candidate_id)
    if not yaml_path.exists():
        raise HTTPException(status_code=404, detail="Candidate not found")

    text = _get_resume_text_by_id(candidate_id)
    return {"text": text, "filename": "resume.txt" if text else ""}


@app.get("/api/candidates/{candidate_id}/resume/md")
async def get_candidate_resume_md(candidate_id: int):
    """Get resume as rendered Markdown (pregenerated by pipeline)."""
    from src.candidate_paths import resume_md_path
    md_path = resume_md_path(candidate_id)
    if md_path.exists():
        return {"markdown": md_path.read_text(), "filename": "resume.md"}

    # Not yet generated — return empty (pipeline will generate it)
    return {"markdown": "", "filename": ""}


@app.get("/api/candidates/{candidate_id}/evaluations")
async def get_candidate_evaluations(candidate_id: int, crew: str = "v2-default"):
    """Get all agent evaluations for a candidate. Uses centralized eval reader."""
    from src.eval_reader import load_evaluations
    evaluations = load_evaluations(candidate_id, crew=crew)

    return {"evaluations": evaluations}


@app.get("/api/search")
async def search_candidates(
    q: str = Query(..., description="Search query"),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    filter_by: str | None = Query(None),
    facet_by: str | None = Query(None),
    sort_by: str = Query("_text_match:desc,applied_at:desc"),
    crew: str = Query("v2-default", description="Crew collection to search"),
    vector_weight: float = Query(0.6, ge=0.0, le=1.0),
):
    """Hybrid text + vector search."""
    _check_typesense()
    # Detect if query is quoted (exact match)
    is_exact = q.startswith('"') and q.endswith('"')

    if is_exact or vector_weight == 0:
        # Pure text search — no vector
        search_params = {
            "q": q,
            "query_by": "full_name,title,company,headline,searchable_text,resume_text",
            "sort_by": sort_by,
            "page": page,
            "per_page": per_page,
            "exclude_fields": "resume_text",
        }
    else:
        # Text search across all fields
        search_params = {
            "q": q,
            "query_by": "full_name,title,company,headline,searchable_text,resume_text",
            "sort_by": sort_by,
            "page": page,
            "per_page": per_page,
            "exclude_fields": "resume_text",
        }

    if filter_by:
        search_params["filter_by"] = filter_by
    if facet_by:
        search_params["facet_by"] = facet_by

    try:
        from src.search.typesense_client import collection_name as _coll_name
        result = app.state.ts_client.collections[_coll_name(crew)].documents.search(
            search_params
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Search failed: {e}")

    hits = [hit["document"] for hit in result.get("hits", [])]
    response = {
        "candidates": hits,
        "total": result.get("found", 0),
        "page": page,
        "per_page": per_page,
    }

    if "facet_counts" in result:
        response["facets"] = result["facet_counts"]

    return response


@app.get("/api/candidates/{candidate_id}/agent-feedback")
async def get_agent_feedback(candidate_id: int):
    """Get all user feedback on agent scores for a candidate."""
    feedbacks = load_all_feedback_for_candidate(candidate_id)
    return {
        "candidate_id": candidate_id,
        "feedbacks": {
            name: fb.model_dump(mode="json")
            for name, fb in feedbacks.items()
        },
    }


@app.post("/api/candidates/{candidate_id}/agent-feedback")
async def post_agent_feedback(candidate_id: int, request: Request):
    """Submit feedback on an agent's score for a dimension."""
    body = await request.json()
    agent_name = body.get("agent_name", "")
    dimension = body.get("dimension")
    agent_score = body.get("agent_score", 0)
    user_score = body.get("user_score", 0)
    comment = body.get("comment", "")

    if not agent_name:
        raise HTTPException(status_code=400, detail="agent_name required")

    if dimension:
        entry = set_dimension_feedback(
            candidate_id, agent_name, dimension,
            float(agent_score), float(user_score), comment,
        )
        return {"status": "ok", "feedback": entry.model_dump()}
    else:
        fb = set_overall_feedback(
            candidate_id, agent_name,
            float(agent_score), float(user_score), comment,
        )
        return {"status": "ok", "feedback": fb.model_dump(mode="json")}


@app.get("/api/candidates/{candidate_id}/annotations")
async def get_annotations(candidate_id: int):
    ann = load_annotations(candidate_id)
    return ann.model_dump(mode="json")


@app.post("/api/candidates/{candidate_id}/annotations")
async def post_annotation(candidate_id: int, request: Request):
    body = await request.json()
    entry = add_annotation(
        candidate_id=candidate_id,
        type=body.get("type", "comment"),
        anchor_type=body.get("anchor_type", ""),
        anchor_ref=body.get("anchor_ref", ""),
        value=body.get("value", ""),
        agent_name=body.get("agent_name", ""),
        author=body.get("author", "reviewer"),
    )
    return {"status": "ok", "annotation": entry.model_dump()}


@app.delete("/api/candidates/{candidate_id}/annotations/{annotation_id}")
async def remove_annotation(candidate_id: int, annotation_id: str):
    if not delete_annotation(candidate_id, annotation_id):
        raise HTTPException(status_code=404, detail="Annotation not found")
    return {"status": "ok"}


@app.delete("/api/candidates/{candidate_id}/agent-feedback/{agent_name}")
async def delete_agent_feedback(candidate_id: int, agent_name: str):
    """Delete all feedback for a specific agent on a candidate."""
    delete_feedback(candidate_id, agent_name)
    return {"status": "ok"}


@app.get("/api/agent-crews")
async def get_agent_crews():
    """List all active agent sets."""
    sets = list_agent_crews()
    return {
        "sets": [
            {
                "name": s.name,
                "parent": s.parent,
                "description": s.description,
                "created_at": s.created_at,
                "changes": s.changes,
                "agents": list(s.agents.keys()),
                "agent_hashes": s.agent_hashes(),
            }
            for s in sets
        ]
    }


@app.get("/api/agent-crews/{set_name}")
async def get_agent_crew(set_name: str):
    """Get details of a specific agent set."""
    try:
        s = load_agent_crew(set_name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Agent set '{set_name}' not found")
    return {
        "name": s.name,
        "parent": s.parent,
        "description": s.description,
        "created_at": s.created_at,
        "changes": s.changes,
        "agents": {name: {"hash": h} for name, h in s.agent_hashes().items()},
        "ranking": s.ranking,
    }


@app.get("/api/agent-crews/{set_name}/candidates/{candidate_id}")
async def get_candidate_evals_for_set(set_name: str, candidate_id: int):
    """Get evaluations for a candidate under a specific agent set."""
    try:
        s = load_agent_crew(set_name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Agent set '{set_name}' not found")

    evals = {}
    for agent_name in s.agents:
        path = s.eval_path(candidate_id, agent_name)
        if path.exists():
            with open(path) as f:
                evals[agent_name] = yaml.safe_load(f)
        # Check blind too
        blind_path = path.with_name(path.stem + "_blind.yaml")
        if blind_path.exists():
            with open(blind_path) as f:
                evals[f"{agent_name}_blind"] = yaml.safe_load(f)

    needed = s.agents_needing_eval(candidate_id)
    return {
        "set_name": set_name,
        "candidate_id": candidate_id,
        "evaluations": evals,
        "agents_cached": [n for n in s.agents if n not in needed],
        "agents_needed": needed,
    }


@app.post("/api/candidates/{candidate_id}/preference")
async def add_preference(candidate_id: int, request: Request):
    """Add a like/dislike signal for a resume section."""
    body = await request.json()
    selection = body.get("selection", "")
    signal = body.get("signal", "")
    section = body.get("section", "")
    note = body.get("note", "")

    if not selection or signal not in ("like", "dislike", "comment"):
        raise HTTPException(status_code=400, detail="selection and signal (like/dislike) required")

    entry = add_signal(candidate_id, selection, signal, section, note)
    return {"status": "ok", "signal": entry.model_dump()}


@app.delete("/api/candidates/{candidate_id}/preference/{index}")
async def remove_preference(candidate_id: int, index: int):
    """Delete a preference signal by index."""
    try:
        delete_signal(candidate_id, index)
    except IndexError:
        raise HTTPException(status_code=404, detail="Signal not found")
    return {"status": "ok"}


@app.get("/api/candidates/{candidate_id}/preferences")
async def get_preferences(candidate_id: int):
    """Get all preference signals for a candidate."""
    prefs = load_preferences(candidate_id)
    return prefs.model_dump(mode="json")


@app.get("/api/pipeline-stats")
async def get_pipeline_stats():
    """Get aggregate pipeline stats from per-candidate state files."""
    from src.pipeline_state import get_aggregate_stats
    return get_aggregate_stats()


@app.get("/api/usage")
async def get_usage(date: str | None = Query(None)):
    """Get API usage summary for a date (default: today)."""
    from src.llm import get_daily_summary
    return get_daily_summary(date)


@app.get("/api/stage/{stage_name}")
async def get_stage_details(stage_name: str):
    """Stage detail — proxy to StateDB cached data."""
    from src.statedb_client import get_status as _get_status, get_stage_detail

    # Status from StateDB
    status = _get_status()
    name_map = {"text_extraction": "txt", "md_conversion": "md", "enrichment": "enrich",
                "screening": "screen", "evaluation": "eval"}
    sname = name_map.get(stage_name, stage_name)
    stage_data = status.get("stages", {}).get(sname, {})

    result = {
        "name": stage_name,
        "total_items": stage_data.get("total", 0),
        "processed_items": stage_data.get("done", 0),
        "failed_items": stage_data.get("fail", 0),
        "message": stage_data.get("message", ""),
    }

    # Cached detail from StateDB (recent activity + cost)
    detail = get_stage_detail(stage_name)
    result["recent_activity"] = detail.get("recent_activity", [])
    result["total_calls_all_time"] = detail.get("total_calls_all_time", 0)
    result["total_cost_all_time"] = detail.get("total_cost_all_time", 0)

    # For evaluation: merge recent activity from eval sub-stage logs directly
    if stage_name == "evaluation":
        from src.stage_log import read_recent
        eval_sub_stages = [
            "eval-advocate-education", "eval-advocate-projects",
            "eval-advocate-work-history", "eval-detector-intern",
            "eval-screener-fit", "eval-screener-quality",
        ]
        combined = []
        for sub in eval_sub_stages:
            agent_name = sub.replace("eval-", "")
            for e in read_recent(sub, limit=5):
                combined.append({
                    "timestamp": e.get("ts", ""),
                    "candidate_id": e.get("cid", ""),
                    "agent": agent_name,
                    "latency_ms": e.get("duration_ms", 0),
                    "cost": e.get("cost", 0),
                    "error": e.get("error"),
                })
        if combined:
            combined.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
            result["recent_activity"] = combined[:20]

    # Throughput
    recent = result["recent_activity"]
    if len(recent) >= 2:
        try:
            from datetime import datetime
            first = datetime.fromisoformat(recent[-1]["timestamp"])
            last = datetime.fromisoformat(recent[0]["timestamp"])
            elapsed = (last - first).total_seconds()
            if elapsed > 0:
                rate = len(recent) / elapsed * 60
                remaining = stage_data.get("remaining", 0)
                eta_min = remaining / rate if rate > 0 else 0
                result["throughput"] = {
                    "items_per_minute": round(rate, 1),
                    "remaining_items": remaining,
                    "eta_minutes": round(eta_min),
                    "eta_hours": round(eta_min / 60, 1),
                }
        except Exception:
            pass

    return result


@app.get("/api/experiments")
async def get_experiments():
    """Proxy to StateDB cached experiments."""
    from src.statedb_client import get_experiments as _get_experiments
    return _get_experiments()


@app.get("/api/rankings")
async def get_rankings(
    method: str = Query("both", description="weighted_average, lexicase, or both"),
    crew: str = Query("v2-default", description="Crew for score loading"),
):
    """Get candidate rankings using different methods."""
    from src.ranking import load_candidate_scores, weighted_average_rank, lexicase_rank, compare_rankings

    # Load all evaluated candidates' scores from per-candidate eval dirs
    from src.candidate_paths import CANDIDATES_BASE
    candidate_scores = {}
    if CANDIDATES_BASE.exists():
        for cdir in CANDIDATES_BASE.iterdir():
            if not cdir.is_dir():
                continue
            try:
                cid = int(cdir.name)
                eval_d = cdir / "evaluations"
                if eval_d.is_dir() and any(eval_d.iterdir()):
                    scores = load_candidate_scores(cid, crew=crew)
                    if scores:
                        candidate_scores[cid] = scores
            except (ValueError, Exception):
                pass

    from src.ranking import pareto_rank

    if method == "weighted_average":
        return {"method": "weighted_average", "rankings": weighted_average_rank(candidate_scores)}
    elif method == "lexicase":
        return {"method": "lexicase", "rankings": lexicase_rank(candidate_scores)}
    elif method == "pareto":
        return {"method": "pareto", "rankings": pareto_rank(candidate_scores)}
    else:
        return compare_rankings(candidate_scores)


@app.get("/api/facets")
async def get_facets(
    facet_by: str = Query("job_categories,status,companies,schools"),
    crew: str = Query("v2-default"),
):
    """Get facet counts for filter dropdowns."""
    _check_typesense()
    try:
        from src.search.typesense_client import collection_name as _coll_name
        result = app.state.ts_client.collections[_coll_name(crew)].documents.search(
            {
                "q": "*",
                "facet_by": facet_by,
                "per_page": 0,
            }
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Facet query failed: {e}")

    facets = {}
    for facet in result.get("facet_counts", []):
        field = facet.get("field_name", "")
        counts = [
            {"value": c["value"], "count": c["count"]} for c in facet.get("counts", [])
        ]
        facets[field] = counts

    return {"facets": facets}


@app.get("/api/errors")
async def get_errors(stage: str | None = Query(None), limit: int = Query(100)):
    """Proxy to StateDB. No caching in web server."""
    from src.statedb_client import get_errors as _statedb_errors
    return _statedb_errors(stage=stage, limit=limit)


@app.get("/api/scatter")
async def get_scatter_data(mode: str = Query("fast"), crew: str = Query("v2-default")):
    """Proxy to StateDB. crew param injects that crew's rankings."""
    from src.statedb_client import _client, _BASE
    try:
        with _client() as c:
            r = c.get(f"{_BASE}/scatter", params={"mode": mode, "crew": crew})
            from fastapi.responses import Response
            return Response(content=r.content, media_type="application/json")
    except Exception:
        return {"candidates": [], "axes": [], "total": 0}


_reputation_cache = None

@app.get("/api/reputation")
async def get_reputation():
    """Reputation lookup for universities and companies (for UI tag shading)."""
    global _reputation_cache
    if _reputation_cache is None:
        import yaml as _yaml
        rep_path = GLIMPSE_CONFIGS_DIR / "reputation.yaml"
        if rep_path.exists():
            with open(rep_path) as f:
                _reputation_cache = _yaml.safe_load(f) or {}
        else:
            _reputation_cache = {"universities": {}, "companies": {}}
    return _reputation_cache
