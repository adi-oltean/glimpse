"""Pipeline readiness probe.

Pipeline has no HTTP health endpoint, so readiness is checked by:
  1. The freshly-forked pid is still alive.
  2. At least one stage entry exists in logs/stages/*/<file> with mtime
     newer than the restart timestamp.

Usage: scripts/_probe_pipeline.py <pid> <restart_epoch_seconds>

Exits 0 if both checks pass. Otherwise prints reason to stderr and exits 1.

DO NOT add bare except: here. See scripts/_probe_statedb.py for the cautionary
tale.
"""

import os
import sys
from pathlib import Path

STAGES_DIR = Path(os.environ.get("GLIMPSE_DATA_DIR", "glimpse-data")) / "logs" / "stages"


def main() -> int:
    if len(sys.argv) != 3:
        print(f"usage: {sys.argv[0]} <pid> <restart_epoch_seconds>",
              file=sys.stderr)
        return 2

    try:
        pid = int(sys.argv[1])
        restart_ts = float(sys.argv[2])
    except ValueError as e:
        print(f"bad args: {e}", file=sys.stderr)
        return 2

    # (1) pid alive?
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        print(f"pid {pid} not alive", file=sys.stderr)
        return 1
    except PermissionError as e:
        # Process exists but we can't signal — count as alive.
        pass
    except Exception as e:
        print(f"UNEXPECTED {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    # (2) any stage log entry newer than restart_ts?
    if not STAGES_DIR.exists():
        print(f"no {STAGES_DIR} directory", file=sys.stderr)
        return 1

    newest = 0.0
    for stage_dir in STAGES_DIR.iterdir():
        if not stage_dir.is_dir():
            continue
        for f in stage_dir.iterdir():
            try:
                mt = f.stat().st_mtime
            except FileNotFoundError:
                continue
            if mt > newest:
                newest = mt

    if newest <= restart_ts:
        print(f"no stage activity since restart "
              f"(newest={newest:.0f}, restart={restart_ts:.0f})",
              file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
