"""Tests for restart readiness probes.

Each probe is a small standalone script that exits 0 if the service is
ready, otherwise prints reason to stderr and exits 1. They guard against
the recurring class of bug where restart scripts return success while
the service is still booting (or silently failed to boot).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable


def _run_probe(script: str, *args: str, cwd: Path | None = None) -> tuple[int, str]:
    """Run a probe script and return (returncode, stderr_text).

    Uses an absolute script path so changing cwd (to test logs/stages
    lookup) doesn't break the script path resolution.
    """
    script_path = str(REPO_ROOT / "scripts" / script)
    result = subprocess.run(
        [PYTHON, script_path, *args],
        capture_output=True,
        text=True,
        cwd=str(cwd or REPO_ROOT),
        env={**os.environ, "GLIMPSE_DATA_DIR": str(cwd)} if cwd else None,
        timeout=10,
    )
    return result.returncode, result.stderr


# ------------ _probe_web.py ------------


def test_probe_web_unreachable_returns_1():
    """When nothing listens on the port, probe exits 1 with a connect error."""
    rc, err = _run_probe("_probe_web.py", "127.0.0.1:1")  # port 1 unreachable
    assert rc == 1
    assert "connect:" in err


def test_probe_web_bad_args_returns_2():
    """Missing args → usage error → exit 2."""
    rc, err = _run_probe("_probe_web.py")
    assert rc == 2
    assert "usage:" in err


@pytest.mark.skipif(os.getenv("TEST_DEMO") != "1", reason="requires the running demo")
def test_probe_web_healthy_returns_0_against_running_server():
    """If the dev server is up on :8001, the probe should succeed.
    Skipped when no server is reachable."""
    import httpx
    address = "127.0.0.1:" + os.getenv("DEMO_PORT", "8001")
    try:
        with httpx.Client(timeout=1) as c:
            r = c.get(f"http://{address}/api/health")
        if r.status_code != 200:
            pytest.skip("dev server not healthy")
    except Exception:
        pytest.skip("dev server not running")

    rc, err = _run_probe("_probe_web.py", address)
    assert rc == 0, f"expected 0, got {rc}; stderr={err!r}"


# ------------ _probe_pipeline.py ------------


def test_probe_pipeline_dead_pid_returns_1():
    """A non-existent pid → exits 1 with 'not alive'."""
    rc, err = _run_probe("_probe_pipeline.py", "99999999", "0")
    assert rc == 1
    # Either 'not alive' or 'no stage activity' depending on whether the
    # pid happens to be in use. The important thing is exit 1, not 0.
    assert rc == 1


def test_probe_pipeline_bad_args_returns_2():
    rc, err = _run_probe("_probe_pipeline.py")
    assert rc == 2
    assert "usage:" in err


def test_probe_pipeline_non_numeric_args_returns_2():
    rc, err = _run_probe("_probe_pipeline.py", "abc", "def")
    assert rc == 2
    assert "bad args:" in err


def test_probe_pipeline_no_stage_activity_returns_1(tmp_path, monkeypatch):
    """Run the probe from a tmpdir with no logs/stages/ — exits 1."""
    # Our own pid is definitely alive.
    my_pid = os.getpid()
    # Use a future timestamp so even if logs/stages exists, nothing matches.
    future_ts = int(time.time()) + 86400

    rc, err = _run_probe(
        "_probe_pipeline.py",
        str(my_pid),
        str(future_ts),
        cwd=tmp_path,  # no logs/stages here
    )
    assert rc == 1
    # Either "no logs/stages directory" or "no stage activity since restart"
    assert "stage" in err.lower() or "logs" in err.lower()


def test_probe_pipeline_with_fresh_stage_activity_returns_0(tmp_path):
    """If logs/stages has a file mtime > restart_ts and pid is alive → 0."""
    stages = tmp_path / "logs" / "stages" / "indexing"
    stages.mkdir(parents=True)
    log_file = stages / "test.jsonl"
    log_file.write_text("{}\n")
    # restart_ts before the file's mtime
    restart_ts = log_file.stat().st_mtime - 10

    my_pid = os.getpid()
    rc, err = _run_probe(
        "_probe_pipeline.py",
        str(my_pid),
        str(int(restart_ts)),
        cwd=tmp_path,
    )
    assert rc == 0, f"expected 0, got {rc}; stderr={err!r}"


# ------------ stderr log capture ------------


def test_restart_web_redirects_stderr():
    """restart_web.sh should reference logs/web-stderr.log."""
    content = (REPO_ROOT / "scripts" / "restart_web.sh").read_text()
    assert "logs/web-stderr.log" in content
    assert "2>" in content  # stderr is redirected somewhere


def test_restart_pipeline_redirects_stderr():
    content = (REPO_ROOT / "scripts" / "restart_pipeline.sh").read_text()
    assert "logs/pipeline-stderr.log" in content
    assert "2>" in content


def test_restart_statedb_redirects_stderr():
    content = (REPO_ROOT / "scripts" / "restart_statedb.sh").read_text()
    assert "logs/statedb-stderr.log" in content
    assert "2>" in content


# ------------ no-bare-except sanity ------------


def test_probes_have_no_bare_except():
    """Bare `except:` swallowed the bug in #9. Make sure we don't repeat it."""
    for probe in ("_probe_web.py", "_probe_pipeline.py", "_probe_statedb.py"):
        content = (REPO_ROOT / "scripts" / probe).read_text()
        # Allow `except Exception` (named) but reject the bare form.
        lines = [
            ln for ln in content.splitlines()
            if ln.strip().startswith("except") and ln.strip().endswith(":")
            and "except:" in ln.replace(" ", "")  # naked except:
            and "except Exception" not in ln
            and not any(exc in ln for exc in ("ConnectError", "ReadError",
                                                "FileNotFoundError",
                                                "ProcessLookupError",
                                                "PermissionError",
                                                "ValueError"))
        ]
        assert not lines, f"{probe} has bare except: {lines}"
