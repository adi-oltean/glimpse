#!/bin/bash
# Stop the opus evaluation pipeline.
set -u
source "$(dirname "$0")/_service_helpers.sh"

kill_by_pattern "run_pipeline.py --crew v1-opus" "Opus pipeline"
