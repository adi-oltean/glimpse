#!/bin/bash
# Start the opus evaluation pipeline as a background process.
# Uses v1-opus crew with --since filter for recent candidates.
set -u

SINCE="${1:-}"
if [ -n "$SINCE" ]; then
  echo "Starting opus pipeline (since=$SINCE)..."
  nohup .venv/bin/python scripts/run_pipeline.py --crew v1-opus --since "$SINCE" > /dev/null 2>&1 &
else
  echo "Starting opus pipeline (all candidates)..."
  nohup .venv/bin/python scripts/run_pipeline.py --crew v1-opus > /dev/null 2>&1 &
fi
echo "Opus pipeline started (pid $!)"
