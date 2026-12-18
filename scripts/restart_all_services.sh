#!/bin/bash
# Restart all services in order: StateDB (wait for ready), web server, pipeline.
set -u
DIR="$(dirname "$0")"
source "$DIR/_service_helpers.sh"

_log "=== RESTART ALL SERVICES ==="

bash "$DIR/restart_statedb.sh"
if [ $? -ne 0 ]; then
    _log "ERROR: StateDB not ready, aborting"
    exit 1
fi

bash "$DIR/restart_web.sh"
bash "$DIR/restart_pipeline.sh"

_log "=== ALL SERVICES RESTARTED ==="
