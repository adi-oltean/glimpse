"""Web server readiness probe.

Used by restart_web.sh. Exits 0 if /api/health returns 200, otherwise prints
the failure reason to stderr and exits 1.

DO NOT add bare except: here. See scripts/_probe_statedb.py for the cautionary
tale of the previous inline version that swallowed a TypeError and made
`restart_statedb.sh` always time out. Narrow excepts only; everything else
should surface as `UNEXPECTED` in the restart log.
"""

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <host:port>", file=sys.stderr)
        return 2

    host_port = sys.argv[1]
    url = f"http://{host_port}/api/health"
    try:
        with httpx.Client(timeout=2, trust_env=False) as client:
            r = client.get(url)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError) as e:
        # Expected during startup: uvicorn hasn't bound the port yet.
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
