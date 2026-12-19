#!/bin/bash
# Restart the pipeline runner. Uses .stop file for graceful shutdown.
# Waits for readiness (pid alive + new stage activity) before exiting.
# See issue #10.
set -u
source "$(dirname "$0")/_service_helpers.sh"

stop_pipeline 120

# Clear stale stop file
.venv/bin/python -c "import sys; sys.path.insert(0,'.'); from src.shutdown import clear_stop; clear_stop()" 2>/dev/null

# Truncate stderr log so each restart leaves a clean forensic trail.
mkdir -p "$GLIMPSE_DATA_DIR/logs"
STDERR_LOG="$GLIMPSE_DATA_DIR/logs/pipeline-stderr.log"
: > "$STDERR_LOG"

RESTART_TS=$(date +%s)
_log "START Pipeline: launching"
nohup .venv/bin/python scripts/run_pipeline.py > /dev/null 2>"$STDERR_LOG" &
PIPE_PID=$!
_log "START Pipeline: pid $PIPE_PID (stderr: $STDERR_LOG)"

# Wait for readiness (up to 90s — first stage tick can take a while if pipeline
# is allocating large work batches). Probe errors are NOT suppressed.
for i in $(seq 1 90); do
    probe_out=$(.venv/bin/python scripts/_probe_pipeline.py "$PIPE_PID" "$RESTART_TS" 2>&1)
    probe_rc=$?
    if [ "$probe_rc" -eq 0 ]; then
        _log "START Pipeline: ready after ${i}s"
        exit 0
    fi
    # If pid is gone, abort early.
    if ! kill -0 "$PIPE_PID" 2>/dev/null; then
        _log "START Pipeline: ABORTED — pid $PIPE_PID died. Check $STDERR_LOG"
        exit 1
    fi
    # Log progress every 10s so failures are visible.
    if [ $(( i % 10 )) -eq 0 ]; then
        _log "START Pipeline: still waiting (${i}s) — last probe: $probe_out"
    fi
    sleep 1
done
_log "START Pipeline: WARNING not ready after 90s — last probe: $probe_out"
_log "START Pipeline: check $STDERR_LOG for startup errors"
exit 1
