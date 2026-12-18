#!/usr/bin/env bash
# Index the currently selected directories without pulling from any remote.
set -euo pipefail
cd "$(dirname "$0")/.."
exec .venv/bin/python -m src.search.rehydrate
