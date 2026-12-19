"""API performance tests — all endpoints must respond within thresholds.

StateDB: <10ms per endpoint (pure in-memory)
Web API: <100ms per endpoint (thin proxy to StateDB/Typesense)

These tests require running StateDB + web server.
Skip if services unavailable.
"""

import os
import time
import pytest
import httpx

STATEDB_SOCKET = ".demo/glimpse-data/.statedb.sock"
WEB_BASE = "http://127.0.0.1:" + os.getenv("DEMO_PORT", "8001")
pytestmark = pytest.mark.skipif(os.getenv("TEST_DEMO") != "1", reason="requires the running demo")
STATEDB_BASE = "http://statedb"

# --- StateDB tests ---

def _statedb_client():
    from pathlib import Path
    if not Path(STATEDB_SOCKET).exists():
        pytest.skip("StateDB not running")
    return httpx.Client(transport=httpx.HTTPTransport(uds=STATEDB_SOCKET), timeout=5)


def test_statedb_health():
    with _statedb_client() as c:
        start = time.time()
        r = c.get(f"{STATEDB_BASE}/health")
        ms = (time.time() - start) * 1000
        assert r.status_code == 200
        assert ms < 10, f"StateDB /health took {ms:.0f}ms (limit: 10ms)"


def test_statedb_stats():
    with _statedb_client() as c:
        start = time.time()
        r = c.get(f"{STATEDB_BASE}/stats")
        ms = (time.time() - start) * 1000
        assert r.status_code == 200
        assert ms < 10, f"StateDB /stats took {ms:.0f}ms"


def test_statedb_status():
    with _statedb_client() as c:
        start = time.time()
        r = c.get(f"{STATEDB_BASE}/status")
        ms = (time.time() - start) * 1000
        assert r.status_code == 200
        assert ms < 10, f"StateDB /status took {ms:.0f}ms"
        data = r.json()
        assert data["total_candidates"] > 0


def test_statedb_work():
    with _statedb_client() as c:
        start = time.time()
        r = c.get(f"{STATEDB_BASE}/work/eval?limit=10")
        ms = (time.time() - start) * 1000
        assert r.status_code == 200
        assert ms < 50, f"StateDB /work took {ms:.0f}ms (limit: 50ms, O(n) scan)"


def test_statedb_errors():
    with _statedb_client() as c:
        start = time.time()
        r = c.get(f"{STATEDB_BASE}/errors?limit=10")
        ms = (time.time() - start) * 1000
        assert r.status_code == 200
        assert ms < 50, f"StateDB /errors took {ms:.0f}ms"


# --- Web API tests ---

def _web_get(path):
    try:
        r = httpx.get(f"{WEB_BASE}{path}", timeout=10)
        return r
    except Exception:
        pytest.skip("Web server not running")


def test_web_status():
    start = time.time()
    r = _web_get("/api/status")
    ms = (time.time() - start) * 1000
    assert r.status_code == 200
    assert ms < 100, f"/api/status took {ms:.0f}ms (limit: 100ms)"


def test_web_candidates():
    start = time.time()
    r = _web_get("/api/candidates?page=1&per_page=10")
    ms = (time.time() - start) * 1000
    assert r.status_code == 200
    assert ms < 100, f"/api/candidates took {ms:.0f}ms"


def test_web_errors():
    start = time.time()
    r = _web_get("/api/errors?limit=10")
    ms = (time.time() - start) * 1000
    assert r.status_code == 200
    assert ms < 100, f"/api/errors took {ms:.0f}ms"


def test_web_health():
    start = time.time()
    r = _web_get("/api/health")
    ms = (time.time() - start) * 1000
    assert r.status_code == 200
    assert ms < 50, f"/api/health took {ms:.0f}ms"
