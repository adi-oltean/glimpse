"""Per-run object store for plan 18 P2 (F2).

Source-of-truth for agent run outputs. Files at:

    glimpse-data/candidates/{cid}/evaluations/{crew}/{agent}/{input_hash}.yaml

are immutable, content-addressed (by transitive `input_hash`), and form
the authoritative record of "this agent ran on this candidate with this
input combination". State.yaml is a derived index that points at these
files; if the index is lost, the verifier (P7) can rebuild it from disk.

This module exposes:

- `agent_run_path(crew, agent, input_hash, candidate_id)` — compute path
- `is_run_done(crew, agent, input_hash, candidate_id)` — does file exist?
- `write_run_with_lock(path, content)` — atomic write with fcntl lock,
  returns True if this writer wrote, False if it found an existing file
- `write_run_if_new(crew, agent, input_hash, candidate_id, content)` —
  convenience wrapper around `write_run_with_lock`
- `composite_run_path(crew, composite_input_hash, candidate_id)` — same
  layout for composite runs

Two workers attempting to write the same `(agent, input_hash)` will
serialize at the lock; the second one sees the file and discards.
LLM non-determinism is not separately preserved per call (perturb the
input if you want distinct outputs).

See plan 18 R7, R8.
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from pathlib import Path

from src.candidate_paths import evaluations_dir as _evaluations_dir

logger = logging.getLogger(__name__)


def agent_run_path(candidate_id: int, crew: str, agent: str,
                   input_hash: str) -> Path:
    """Path of the per-run object file for an agent on a candidate."""
    return _evaluations_dir(candidate_id) / crew / agent / f"{input_hash}.yaml"


def composite_run_path(candidate_id: int, crew: str,
                       composite_input_hash: str) -> Path:
    """Path of the per-composite object file."""
    return _evaluations_dir(candidate_id) / crew / "composite" / f"{composite_input_hash}.yaml"


def is_run_done(candidate_id: int, crew: str, agent: str,
                input_hash: str) -> bool:
    """True iff the per-run object file exists at the expected path.

    Plan 18 R7: done-ness is *file existence*, not a flag.
    """
    return agent_run_path(candidate_id, crew, agent, input_hash).exists()


def is_composite_done(candidate_id: int, crew: str,
                      composite_input_hash: str) -> bool:
    return composite_run_path(candidate_id, crew, composite_input_hash).exists()


@contextmanager
def _file_lock(lock_path: Path):
    """Acquire an exclusive fcntl lock on `lock_path`. Creates the file
    if it doesn't exist. Releases on exit.

    The lock target is a sibling `.lock` file (not the data file itself)
    so the data file write doesn't have to interleave with lock state.
    """
    import fcntl  # POSIX only

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _atomic_write_text(path: Path, content: str) -> None:
    """Write `content` to `path` atomically via write-then-rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def write_run_with_lock(path: Path, content: str) -> bool:
    """Write `content` to `path` atomically, serializing concurrent writers
    via a per-file fcntl lock.

    Returns True if this writer wrote the file. Returns False if the file
    already existed when the lock was acquired (someone else got there
    first; this writer's content is discarded).

    The lock file is `path.with_suffix(path.suffix + ".lock")`. It is
    created on first use and persists; it's harmless to keep around.
    """
    lock_path = path.with_suffix(path.suffix + ".lock")
    with _file_lock(lock_path):
        if path.exists():
            return False
        _atomic_write_text(path, content)
        return True


def write_run_if_new(candidate_id: int, crew: str, agent: str,
                     input_hash: str, content: str) -> bool:
    """Convenience: compute the agent run path then write with lock.
    Returns True if this writer wrote, False if a file already existed."""
    return write_run_with_lock(
        agent_run_path(candidate_id, crew, agent, input_hash), content)


def write_composite_if_new(candidate_id: int, crew: str,
                           composite_input_hash: str, content: str) -> bool:
    """Same as `write_run_if_new` but for composite runs."""
    return write_run_with_lock(
        composite_run_path(candidate_id, crew, composite_input_hash), content)


def list_runs_for_agent(candidate_id: int, crew: str,
                        agent: str) -> list[Path]:
    """All historical runs for an agent on a candidate (one per input_hash).
    Plan 18 R5: the directory listing IS the history."""
    agent_dir = _evaluations_dir(candidate_id) / crew / agent
    if not agent_dir.exists():
        return []
    return sorted(p for p in agent_dir.iterdir()
                  if p.is_file() and p.suffix == ".yaml" and not p.name.endswith(".lock"))


def list_runs_for_composite(candidate_id: int, crew: str) -> list[Path]:
    """All historical composite runs for a candidate."""
    comp_dir = _evaluations_dir(candidate_id) / crew / "composite"
    if not comp_dir.exists():
        return []
    return sorted(p for p in comp_dir.iterdir()
                  if p.is_file() and p.suffix == ".yaml" and not p.name.endswith(".lock"))
