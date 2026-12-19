"""Candidate file path resolver.

All per-candidate data lives in glimpse-data/candidates/{id}/.
Old scattered directories have been moved to glimpse-data/old/.
"""

import os
from contextlib import contextmanager
from pathlib import Path
from src.config import GLIMPSE_DATA_DIR

CANDIDATES_BASE = GLIMPSE_DATA_DIR / "candidates"


def profile_path(candidate_id: int) -> Path:
    return CANDIDATES_BASE / str(candidate_id) / "profile.yaml"


def cv_path(candidate_id: int) -> Path | None:
    cdir = CANDIDATES_BASE / str(candidate_id)
    if cdir.is_dir():
        for f in cdir.glob("cv.*"):
            return f
    return None


def resume_txt_path(candidate_id: int) -> Path:
    return CANDIDATES_BASE / str(candidate_id) / "resume.txt"


def resume_md_path(candidate_id: int) -> Path:
    return CANDIDATES_BASE / str(candidate_id) / "resume.md"


def state_path(candidate_id: int) -> Path:
    return CANDIDATES_BASE / str(candidate_id) / "state.yaml"


def screening_path(candidate_id: int) -> Path:
    return CANDIDATES_BASE / str(candidate_id) / "screening.yaml"


def evaluations_dir(candidate_id: int) -> Path:
    return CANDIDATES_BASE / str(candidate_id) / "evaluations"


def annotations_path(candidate_id: int) -> Path:
    return CANDIDATES_BASE / str(candidate_id) / "annotations.yaml"


def preferences_path(candidate_id: int) -> Path:
    return CANDIDATES_BASE / str(candidate_id) / "preferences.yaml"


def feedback_dir(candidate_id: int) -> Path:
    return CANDIDATES_BASE / str(candidate_id) / "agent-feedback"


def candidate_dir(candidate_id: int) -> Path:
    d = CANDIDATES_BASE / str(candidate_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def profile_lock_path(candidate_id: int) -> Path:
    """Sibling lock file for `profile.yaml`. Created lazily; persists."""
    return CANDIDATES_BASE / str(candidate_id) / ".profile.lock"


@contextmanager
def with_profile_lock(candidate_id: int):
    """Context manager: hold an exclusive fcntl lock on the candidate's
    profile.yaml. Plan 18 F6: any code that does load → modify → save on
    profile.yaml must wrap the whole sequence in this lock so concurrent
    writers (e.g., enrich.py and the detector framework's tag append)
    don't lose each other's modifications.

    Usage:
        with with_profile_lock(cid):
            cand = load_candidate_yaml(profile_path(cid))
            cand.tags.append("intern")
            save_candidate_yaml(cand, profile_path(cid))

    Plus the atomic write-then-rename inside `save_candidate_yaml` (plan
    18 F6) ensures readers never see a truncated file.

    POSIX-only: uses fcntl.flock. Lock file is created lazily and
    persists; harmless to keep on disk.
    """
    import fcntl  # POSIX only

    lock = profile_lock_path(candidate_id)
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def get_resume_text(candidate_id: int, attachments: list | None = None) -> str:
    """Get best available resume text: MD > txt > extract from PDF.

    This is the single source of truth for resume text lookup.
    All pipeline stages and API endpoints should use this.
    """
    md = resume_md_path(candidate_id)
    if md.exists():
        text = md.read_text()
        if text.strip():
            return text

    txt = resume_txt_path(candidate_id)
    if txt.exists():
        text = txt.read_text()
        if text.strip():
            return text

    # Last resort: extract from CV file
    pdf = cv_path(candidate_id)
    if pdf:
        try:
            from src.agents.resume_parser import extract_resume_text as extract
            text = extract(pdf)
            if text:
                return text
        except Exception:
            pass

    return ""
