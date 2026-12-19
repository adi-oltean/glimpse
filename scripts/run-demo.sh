#!/usr/bin/env bash
# Run the local UI against the generated fixtures and a disposable search index.
set -euo pipefail
cd "$(dirname "$0")/.."
python=.venv/bin/python
export GLIMPSE_DEMO=1 GLIMPSE_DATA_DIR="$PWD/.demo/glimpse-data" GLIMPSE_CONFIGS_DIR="$PWD/.demo/glimpse-config"
for dir in "$GLIMPSE_CONFIGS_DIR" "$GLIMPSE_DATA_DIR"; do
    if [[ ! -f "$dir/.synthetic" || -L "$dir" ]]; then
        echo "Expected generated demo files in $dir. See README.md." >&2
        exit 1
    fi
done
if [[ -e "$GLIMPSE_DATA_DIR/.statedb.sock" ]]; then
    echo "Demo socket already exists. Check for a running demo." >&2
    exit 1
fi
unset ANTHROPIC_API_KEY GREENHOUSE_CLIENT_ID GREENHOUSE_CLIENT_SECRET \
    GREENHOUSE_HARVEST_CLIENT_SECRET GREENHOUSE_ON_BEHALF_OF SLACK_BOT_TOKEN SLACK_USER_ID
export TYPESENSE_HOST=127.0.0.1
TYPESENSE_API_KEY=$("$python" -c 'import secrets; print(secrets.token_hex(24))')
export TYPESENSE_API_KEY
container=$(docker run -d --rm -p 127.0.0.1::8108 -e TYPESENSE_API_KEY \
    typesense/typesense:27.1 --data-dir /tmp)
cleanup() {
    if [[ -n "${db_pid:-}" ]]; then
        kill "$db_pid" 2>/dev/null || true
        wait "$db_pid" 2>/dev/null || true
    fi
    docker stop --time 3 "$container" >/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT TERM
address=$(docker port "$container" 8108/tcp)
export TYPESENSE_PORT="${address##*:}"
"$python" scripts/run_statedb.py &
db_pid=$!
"$python" - <<'PY'
import os
import time

import httpx
from src.statedb_client import is_available

url = "http://127.0.0.1:" + os.environ["TYPESENSE_PORT"] + "/health"
with httpx.Client(trust_env=False, timeout=1) as client:
    for _ in range(480):
        try:
            if is_available() and client.get(url).is_success:
                break
        except httpx.HTTPError:
            pass
        time.sleep(.25)
    else:
        raise SystemExit("Demo services did not become ready within 120 seconds")

from src.ranking_stage import run_rankings
from src.search.incremental_index import run_incremental_index
print("Ranking the generated profiles...", flush=True)
if not run_rankings():
    raise SystemExit("The example dataset has no scores")
print("Indexing résumés and building the scatter plot...", flush=True)
run_incremental_index(once=True)
PY
"$python" -m uvicorn src.api.main:app --host 127.0.0.1 --port "${DEMO_PORT:-8001}"
