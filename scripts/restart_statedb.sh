#!/bin/bash
# Restart the StateDB process. Waits for readiness before exiting.
set -u
source "$(dirname "$0")/_service_helpers.sh"

SOCK="$GLIMPSE_DATA_DIR/.statedb.sock"

kill_by_pattern "run_statedb.py" "StateDB" 60
rm -f "$SOCK"

# Truncate stderr log so each restart leaves a clean forensic trail.
mkdir -p "$GLIMPSE_DATA_DIR/logs"
STDERR_LOG="$GLIMPSE_DATA_DIR/logs/statedb-stderr.log"
: > "$STDERR_LOG"

_log "START StateDB: launching"
nohup .venv/bin/python scripts/run_statedb.py > /dev/null 2>"$STDERR_LOG" &
_log "START StateDB: pid $! (stderr: $STDERR_LOG)"

# Wait for readiness (up to 120s — cold start can take 50s+).
# DO NOT suppress probe errors. A silent except: here previously hid a TypeError
# from a wrong httpx API call, causing the probe to ALWAYS time out. See plan 15.
for i in $(seq 1 120); do
    probe_out=$(.venv/bin/python scripts/_probe_statedb.py "$SOCK" 2>&1)
    probe_rc=$?
    if [ "$probe_rc" -eq 0 ]; then
        _log "START StateDB: ready after ${i}s"
        exit 0
    fi
    # Log probe errors every 10s so failures are visible.
    if [ $(( i % 10 )) -eq 0 ]; then
        _log "START StateDB: still waiting (${i}s) — last probe: $probe_out"
    fi
    sleep 1
done
_log "START StateDB: WARNING not ready after 120s — last probe: $probe_out"
_log "START StateDB: check $STDERR_LOG for startup errors"
exit 1
