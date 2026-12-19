#!/bin/bash
# Stop StateDB gracefully. SIGTERM + patient wait (60s).
set -u
source "$(dirname "$0")/_service_helpers.sh"

SOCK="$GLIMPSE_DATA_DIR/.statedb.sock"

kill_by_pattern "run_statedb.py" "StateDB" 60
rm -f "$SOCK"
