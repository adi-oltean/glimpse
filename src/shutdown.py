"""Graceful shutdown, kill, and pause for pipeline stages.

Plan 18 R10 / F7: four control files with unambiguous semantics:

  .pause             → temporarily freeze ALL stages (resumable)
  .pause.{stage}     → temporarily freeze one stage (resumable)
  .kill              → permanent shutdown of ALL stages (not resumable
                       without restart)
  .kill.{stage}      → permanent shutdown of one stage (not resumable
                       without restart)

Pause: thread sleeps in its loop and re-checks each tick. Removing the
pause file resumes work within one tick interval.

Kill: thread exits cleanly. The thread is GONE; restoring it requires
a pipeline restart.

Legacy `.stop` and `.stop.{stage}` are treated as deprecated aliases for
`.kill` / `.kill.{stage}` (with a warning in the log).

Examples:
  touch glimpse-data/.pause.eval-detector-intern   # freeze one stage
  rm    glimpse-data/.pause.eval-detector-intern   # resume it
  touch glimpse-data/.kill                          # shut everything down
  touch glimpse-data/.kill.indexing                 # kill one stage forever

The separate "pause after candidate ID" mechanism (`.pause.{stage}.after_{id}`)
is still supported via `is_paused()` and is unrelated to the four
control files above.
"""

import logging
from pathlib import Path

from src.config import GLIMPSE_DATA_DIR

logger = logging.getLogger(__name__)

# Legacy: still supported as deprecated alias for .kill
STOP_FILE = GLIMPSE_DATA_DIR / ".stop"

# Plan 18 F7
KILL_FILE = GLIMPSE_DATA_DIR / ".kill"
PAUSE_FILE = GLIMPSE_DATA_DIR / ".pause"


def _resolve_dir(data_dir: Path | None) -> Path:
    """Allow tests to inject a temp dir."""
    return Path(data_dir) if data_dir else GLIMPSE_DATA_DIR


def request_stop(reason: str = "", stage: str | None = None) -> None:
    """Request stop. If stage is given, only that stage stops.

    Legacy entry point — writes a `.stop` / `.stop.{stage}` file. New
    code should use `request_kill` for explicit semantics.
    """
    path = GLIMPSE_DATA_DIR / f".stop.{stage}" if stage else STOP_FILE
    path.write_text(f"{reason}\n")
    logger.info("Stop requested%s: %s", f" for {stage}" if stage else "", reason or "manual")


def request_kill(reason: str = "", stage: str | None = None) -> None:
    """Plan 18 F7: ask a stage to exit permanently. Not resumable
    without a pipeline restart."""
    path = GLIMPSE_DATA_DIR / f".kill.{stage}" if stage else KILL_FILE
    path.write_text(f"{reason}\n")
    logger.info("Kill requested%s: %s", f" for {stage}" if stage else "", reason or "manual")


def request_pause(reason: str = "", stage: str | None = None) -> None:
    """Plan 18 F7: ask a stage to temporarily freeze. Resumable by
    deleting the .pause / .pause.{stage} file."""
    path = GLIMPSE_DATA_DIR / f".pause.{stage}" if stage else PAUSE_FILE
    path.write_text(f"{reason}\n")
    logger.info("Pause requested%s: %s", f" for {stage}" if stage else "", reason or "manual")


def _check_control_file(prefix: str, stage: str | None,
                        data_dir: Path | None) -> bool:
    """Check the global file `{prefix}` and the per-stage variant
    `{prefix}.{stage}` (with hierarchical fallbacks for eval workers).
    Returns True if any matching control file exists.
    """
    base = _resolve_dir(data_dir)
    if (base / prefix).exists():
        return True
    if stage:
        if (base / f"{prefix}.{stage}").exists():
            return True
        # Hierarchical: a worker like eval-advocate-education-w0 also
        # honors .{prefix}.eval-advocate-education and .{prefix}.evaluation
        if "-w" in stage:
            parent = stage.rsplit("-w", 1)[0]
            if (base / f"{prefix}.{parent}").exists():
                return True
        if stage.startswith("eval-"):
            if (base / f"{prefix}.evaluation").exists():
                return True
    return False


def should_kill(stage: str | None = None,
                data_dir: Path | None = None) -> bool:
    """Plan 18 F7 / R10: check if a permanent shutdown was requested.

    Checks `.kill` / `.kill.{stage}` AND the legacy `.stop` /
    `.stop.{stage}` aliases. Logs a deprecation warning the first time a
    legacy `.stop*` file triggers.
    """
    if _check_control_file(".kill", stage, data_dir):
        return True
    if _check_control_file(".stop", stage, data_dir):
        if not _STOP_DEPRECATION_WARNED:
            _warn_stop_deprecated()
        return True
    return False


def should_pause(stage: str | None = None,
                 data_dir: Path | None = None) -> bool:
    """Plan 18 F7 / R10: check if a temporary freeze was requested.

    Checks `.pause` and `.pause.{stage}` (with hierarchical eval-stage
    fallbacks). The per-candidate boundary mechanism `.pause.{stage}.after_*`
    is a SEPARATE concept handled by `is_paused()`.
    """
    base = _resolve_dir(data_dir)
    if (base / ".pause").exists():
        return True
    if stage:
        if (base / f".pause.{stage}").exists():
            return True
        if "-w" in stage:
            parent = stage.rsplit("-w", 1)[0]
            if (base / f".pause.{parent}").exists():
                return True
        if stage.startswith("eval-"):
            if (base / ".pause.evaluation").exists():
                return True
    return False


_STOP_DEPRECATION_WARNED = False


def _warn_stop_deprecated() -> None:
    global _STOP_DEPRECATION_WARNED
    _STOP_DEPRECATION_WARNED = True
    logger.warning(
        "DEPRECATION: legacy .stop / .stop.{stage} file detected. "
        "These are aliases for .kill / .kill.{stage} (plan 18 F7). "
        "Use .kill for permanent shutdown or .pause for temporary freeze."
    )


def should_stop(stage: str | None = None) -> bool:
    """Backward-compat shim for callers that haven't been updated to
    `should_kill`. Behavior identical to `should_kill`: returns True for
    both .kill and .stop control files. New code should call
    `should_kill` or `should_pause` explicitly.
    """
    return should_kill(stage)


def is_paused(stage: str, candidate_id: int) -> bool:
    """Check if a stage is paused for this candidate.

    A pause file .pause.<stage>.after_<id> means: process candidates
    up to and including <id>, skip anything beyond.

    Returns True if the candidate should be SKIPPED (i.e. is beyond the pause boundary).
    """
    for f in GLIMPSE_DATA_DIR.glob(f".pause.{stage}.after_*"):
        try:
            boundary_id = int(f.name.split("after_")[1])
            if candidate_id > boundary_id:
                return True
        except (IndexError, ValueError):
            pass
    return False


def get_pause_boundary(stage: str) -> int | None:
    """Get the pause boundary ID for a stage, or None if not paused."""
    for f in GLIMPSE_DATA_DIR.glob(f".pause.{stage}.after_*"):
        try:
            return int(f.name.split("after_")[1])
        except (IndexError, ValueError):
            pass
    return None


def clear_stop(stage: str | None = None) -> None:
    """Clear stop request. If stage given, clear only that stage's stop."""
    if stage:
        path = GLIMPSE_DATA_DIR / f".stop.{stage}"
        if path.exists():
            path.unlink()
            logger.info("Stop cleared for %s", stage)
    else:
        if STOP_FILE.exists():
            STOP_FILE.unlink()
            logger.info("Stop cleared")
        for f in GLIMPSE_DATA_DIR.glob(".stop.*"):
            f.unlink()
            logger.info("Stop cleared for %s", f.name.split(".", 2)[2])


def clear_pause(stage: str | None = None) -> None:
    """Clear pause files. If stage given, clear only that stage's pause."""
    pattern = f".pause.{stage}.*" if stage else ".pause.*"
    for f in GLIMPSE_DATA_DIR.glob(pattern):
        f.unlink()
        logger.info("Pause cleared: %s", f.name)
