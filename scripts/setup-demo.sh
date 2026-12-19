#!/usr/bin/env bash
# Generate both demo directories if no sample repositories have been cloned.
set -euo pipefail
cd "$(dirname "$0")/.."
bash scripts/setup-local.sh
if [[ ! -e .demo/glimpse-data && ! -e .demo/glimpse-config ]]; then
    .venv/bin/python -m scripts.generate_demo
fi
exec bash scripts/run-demo.sh
