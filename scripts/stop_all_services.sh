#!/bin/bash
# Stop all Glimpse services: StateDB first (triggers pipeline exit), then pipeline, then web.
set -u
source "$(dirname "$0")/_service_helpers.sh"

echo "Stopping all services..."

# 1. StateDB first — pipeline workers detect loss and begin exiting
kill_by_pattern "run_statedb.py" "StateDB" 60
rm -f "$GLIMPSE_DATA_DIR"/.statedb.sock

# 2. Pipeline — should already be exiting, .stop file catches stragglers
stop_pipeline 120

# 3. Web server — stateless, quick stop
kill_by_pattern "uvicorn src.api.main:app" "Web server" 15

echo "All services stopped."
