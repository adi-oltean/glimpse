"""StateDB readiness probe.

Used by restart_statedb.sh. Exits 0 if /health returns 200, otherwise prints
the failure reason to stderr and exits 1.

DO NOT add bare except: here. The previous inline version swallowed a TypeError
from a wrong httpx API call (httpx.get(transport=...) instead of
httpx.Client(transport=...)), causing the probe to ALWAYS fail and the restart
orchestrator to report "not ready after 120s" even when StateDB was healthy.
See docs/plans/15-readiness-probe-bug.md.
"""

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <socket-path>", file=sys.stderr)
        return 2

    sock = sys.argv[1]
    try:
        with httpx.Client(
            transport=httpx.HTTPTransport(uds=sock), timeout=2
        ) as client:
            r = client.get("http://statedb/health")
    except (httpx.ConnectError, httpx.ReadError, FileNotFoundError) as e:
        # Expected during startup: socket not yet listening.
        print(f"connect: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        # Unexpected — print loudly so the bug is visible in the restart log.
        print(f"UNEXPECTED {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    if r.status_code != 200:
        print(f"http {r.status_code}: {r.text[:200]}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
