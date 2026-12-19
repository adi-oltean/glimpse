# Shared helpers for service scripts. Source this, don't run it.

GLIMPSE_DATA_DIR=$(.venv/bin/python -c 'from src.config import GLIMPSE_DATA_DIR; print(GLIMPSE_DATA_DIR)') || exit 1
export GLIMPSE_DATA_DIR
RESTART_LOG="$GLIMPSE_DATA_DIR/logs/restarts/$(date -u +%Y-%m-%d).log"
mkdir -p "$(dirname "$RESTART_LOG")" 2>/dev/null

_log() {
    local msg="$(date -u +%Y-%m-%dT%H:%M:%S) $1"
    echo "$msg"
    echo "$msg" >> "$RESTART_LOG"
}

# Send SIGTERM and wait patiently. No SIGKILL unless explicitly requested.
# Usage: kill_by_pattern <grep_pattern> <label> [timeout_seconds]
kill_by_pattern() {
    local pattern="$1"
    local label="$2"
    local timeout="${3:-30}"
    local pid
    pid=$(ps aux | grep "$pattern" | grep python | grep -v grep | awk '{print $2}' | tail -1)
    if [ -z "$pid" ]; then
        _log "STOP $label: not running"
        return 0
    fi

    _log "STOP $label: sending SIGTERM to pid $pid"
    kill "$pid"
    local start=$(date +%s)
    local elapsed=0
    local last_log=0

    while kill -0 "$pid" 2>/dev/null; do
        elapsed=$(( $(date +%s) - start ))
        if [ "$elapsed" -ge "$timeout" ]; then
            _log "STOP $label: still alive after ${elapsed}s — investigating"
            # Log what the process is doing
            local cmdline=$(cat /proc/$pid/cmdline 2>/dev/null | tr '\0' ' ')
            local children=$(ls /proc/$pid/task/$pid/children 2>/dev/null)
            _log "STOP $label: cmdline=$cmdline"
            _log "STOP $label: children=$children"
            _log "STOP $label: WARNING — did not exit within ${timeout}s. NOT killing. Investigate manually."
            return 1
        fi
        # Log progress every 10s
        if [ $(( elapsed - last_log )) -ge 10 ]; then
            _log "STOP $label: still waiting (${elapsed}s, pid $pid)..."
            last_log=$elapsed
        fi
        sleep 2
    done

    elapsed=$(( $(date +%s) - start ))
    _log "STOP $label: exited cleanly after ${elapsed}s"
    return 0
}

# Stop pipeline via .stop file — no SIGTERM, no kill.
# Pipeline threads check should_stop() and exit on their own.
stop_pipeline() {
    local label="Pipeline"
    local timeout="${1:-120}"
    local pid
    pid=$(ps aux | grep "run_pipeline.py" | grep python | grep -v grep | awk '{print $2}' | tail -1)
    if [ -z "$pid" ]; then
        _log "STOP $label: not running"
        return 0
    fi

    _log "STOP $label: creating .stop file for pid $pid"
    .venv/bin/python -c "import sys; sys.path.insert(0,'.'); from src.shutdown import request_stop; request_stop('service restart')" 2>/dev/null

    local start=$(date +%s)
    local elapsed=0
    local last_log=0

    while kill -0 "$pid" 2>/dev/null; do
        elapsed=$(( $(date +%s) - start ))
        if [ "$elapsed" -ge "$timeout" ]; then
            _log "STOP $label: STUCK after ${elapsed}s — investigating children"
            # List surviving children
            for cpid in $(ps --ppid "$pid" -o pid= 2>/dev/null); do
                local cmd=$(cat /proc/$cpid/cmdline 2>/dev/null | tr '\0' ' ')
                _log "STOP $label:   child pid=$cpid cmd=$cmd"
            done
            _log "STOP $label: WARNING — did not exit within ${timeout}s. NOT killing. Investigate manually."
            return 1
        fi
        # Log child processes every 10s
        if [ $(( elapsed - last_log )) -ge 10 ]; then
            local nchildren=$(ps --ppid "$pid" -o pid= 2>/dev/null | wc -l)
            _log "STOP $label: waiting (${elapsed}s, pid $pid, $nchildren children)..."
            last_log=$elapsed
        fi
        sleep 2
    done

    elapsed=$(( $(date +%s) - start ))
    _log "STOP $label: exited cleanly after ${elapsed}s"
    return 0
}
