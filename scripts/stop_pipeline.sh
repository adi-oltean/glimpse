#!/bin/bash
# Stop pipeline gracefully via .stop file. No SIGTERM, no kill.
set -u
source "$(dirname "$0")/_service_helpers.sh"
stop_pipeline 120
