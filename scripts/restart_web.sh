#!/bin/bash
# Restart the web server. Stateless — SIGKILL OK as last resort.
# Waits for readiness via /api/health before exiting. See issue #10.
set -u
source "$(dirname "$0")/_service_helpers.sh"

kill_by_pattern "uvicorn src.api.main:app" "Web server" 15

# Truncate stderr log so each restart leaves a clean forensic trail.
mkdir -p "$GLIMPSE_DATA_DIR/logs"
STDERR_LOG="$GLIMPSE_DATA_DIR/logs/web-stderr.log"
: > "$STDERR_LOG"

_log "START Web: launching"
nohup .venv/bin/python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8001 \
    > /dev/null 2>"$STDERR_LOG" &
WEB_PID=$!
_log "START Web: pid $WEB_PID (stderr: $STDERR_LOG)"

# Wait for readiness (up to 30s — typical uvicorn boot is 2-5s).
# Probe errors are NOT suppressed. See plan 15 for why.
for i in $(seq 1 30); do
    probe_out=$(.venv/bin/python scripts/_probe_web.py "127.0.0.1:8001" 2>&1)
    probe_rc=$?
    if [ "$probe_rc" -eq 0 ]; then
        _log "START Web: ready after ${i}s"
        exit 0
    fi
    # Log progress every 10s so failures are visible.
    if [ $(( i % 10 )) -eq 0 ]; then
        _log "START Web: still waiting (${i}s) — last probe: $probe_out"
    fi
    sleep 1
done
_log "START Web: WARNING not ready after 30s — last probe: $probe_out"
_log "START Web: check $STDERR_LOG for startup errors"
exit 1
