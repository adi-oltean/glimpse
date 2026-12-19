"""Data models for candidates, applications, and evaluations."""

import logging
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from src.yaml_io import load_yaml

logger = logging.getLogger(__name__)


class ApplicationStatus(str, Enum):
    IN_PROCESS = "in_process"
    REJECTED = "rejected"
    HIRED = "hired"
    CONVERTED = "converted"


class Application(BaseModel):
    id: int
    job_id: int
    stage_name: str | None = None
    status: ApplicationStatus = ApplicationStatus.IN_PROCESS
    created_at: datetime | None = None
    updated_at: datetime | None = None
    rejected_at: datetime | None = None
    rejected_by: str | None = None
    rejection_reason: str | None = None


class Attachment(BaseModel):
    id: int
    filename: str
    local_path: str | None = None


class Candidate(BaseModel):
    id: int
    first_name: str = ""
    last_name: str = ""
    email: str | None = None
    phone: str | None = None
    company: str | None = None
    title: str | None = None

    applications: list[Application] = Field(default_factory=list)
    attachments: list[Attachment] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

    headline: str | None = None
    schools: list[str] = Field(default_factory=list)
    companies: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)

    greenhouse_url: str | None = None
    synced_at: datetime | None = None
    status: str = "active"

    # Plan 18 P9 cleanup: `tier` and `composite_score` are deprecated
    # global fields. They're
    # kept on the model with default None ONLY to allow legacy
    # profile.yaml files to load without raising. Pydantic accepts the
    # field if present in the dict; readers must NOT consume them —
    # use the per-crew `eval.{crew}.score` and `eval.{crew}.tier` from
    # state.yaml instead. Will be removed in a follow-up after a
    # one-shot script strips them from existing profile.yaml files.
    tier: str | None = None
    composite_score: float | None = None


class Evaluation(BaseModel):
    candidate_id: int
    agent_name: str
    agent_type: str
    layer: str
    blind: bool = False

    scores: dict[str, float] = Field(default_factory=dict)
    overall_score: float | None = None
    justifications: dict[str, str] = Field(default_factory=dict)
    red_flags: list[str] = Field(default_factory=list)
    key_strengths: list[str] = Field(default_factory=list)
    brief: str = ""  # advocacy brief: strongest case for this candidate

    evaluated_at: datetime | None = None


class CandidateSearchDoc(BaseModel):
    id: str
    first_name: str = ""
    last_name: str = ""
    full_name: str = ""
    email: str = ""
    company: str = ""
    title: str = ""
    headline: str = ""

    schools: list[str] = Field(default_factory=list)
    companies: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

    job_ids: list[int] = Field(default_factory=list)
    job_categories: list[str] = Field(default_factory=list)
    application_statuses: list[str] = Field(default_factory=list)

    tier: str = ""
    composite_score: float = 0.0
    status: str = "active"

    synced_at: int = 0
    applied_at: int = 0        # earliest application timestamp
    rejected_at: int = 0       # rejection timestamp (0 if not rejected)
    index_hash: str = ""       # content hash from state.yaml for change detection
    searchable_text: str = ""
    resume_text: str = ""

    @staticmethod
    def _load_index_hash(candidate_id: int) -> str:
        try:
            from src.pipeline_state import load_state
            state = load_state(candidate_id)
            return state.get("index_hash", "")
        except Exception:
            return ""

    @classmethod
    def from_candidate(
        cls,
        candidate: Candidate,
        job_category_map: dict[int, str] | None = None,
    ) -> "CandidateSearchDoc":
        """Convert a Candidate to a flat Typesense search document.

        job_category_map: optional mapping of job_id -> category string.
        """
        if job_category_map is None:
            job_category_map = {}

        job_ids = list({a.job_id for a in candidate.applications})
        job_categories = list({
            job_category_map[jid]
            for jid in job_ids
            if jid in job_category_map
        })
        app_statuses = list({a.status.value for a in candidate.applications})

        full_name = f"{candidate.first_name} {candidate.last_name}".strip()
        parts = [
            full_name,
            candidate.title or "",
            candidate.company or "",
            candidate.headline or "",
            " ".join(candidate.skills),
            " ".join(candidate.schools),
            " ".join(candidate.companies),
        ]
        searchable_text = " ".join(p for p in parts if p)

        synced_at = 0
        if candidate.synced_at:
            synced_at = int(candidate.synced_at.timestamp())

        # Application dates
        from datetime import datetime, timezone
        applied_at = 0
        rejected_at = 0
        for app in candidate.applications:
            if app.created_at:
                ts = int(app.created_at.timestamp()) if isinstance(app.created_at, datetime) else 0
                if ts and (applied_at == 0 or ts < applied_at):
                    applied_at = ts
            if app.rejected_at:
                ts = int(app.rejected_at.timestamp()) if isinstance(app.rejected_at, datetime) else 0
                if ts > rejected_at:
                    rejected_at = ts

        return cls(
            id=str(candidate.id),
            first_name=candidate.first_name,
            last_name=candidate.last_name,
            full_name=full_name,
            email=candidate.email or "",
            company=candidate.company or "",
            title=candidate.title or "",
            headline=candidate.headline or "",
            schools=candidate.schools,
            companies=candidate.companies,
            skills=candidate.skills,
            tags=candidate.tags,
            job_ids=job_ids,
            job_categories=job_categories,
            application_statuses=app_statuses,
            tier=candidate.tier or "",
            composite_score=candidate.composite_score or 0.0,
            status=candidate.status,
            synced_at=synced_at,
            applied_at=applied_at,
            rejected_at=rejected_at,
            index_hash=cls._load_index_hash(candidate.id),
            searchable_text=searchable_text,
        )


def load_candidate_yaml(path: Path) -> Candidate:
    with open(path) as f:
        data = load_yaml(f)
    if not data:
        raise ValueError(f"Empty YAML file: {path}")
    return Candidate(**data)


def save_candidate_yaml(candidate: Candidate, path: Path) -> None:
    """Atomically save a Candidate to its profile.yaml file.

    Plan 18 F6: write-then-rename so a crash mid-write never leaves a
    truncated file. Concurrent writers (e.g. enrich.py + the detector
    framework's tag append) should use `with_profile_lock(cid)` from
    `src.candidate_paths` to serialize their read-modify-write cycle;
    this function only handles the atomic write.
    """
    import os
    path.parent.mkdir(parents=True, exist_ok=True)
    data = candidate.model_dump(mode="json")
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)  # atomic on POSIX


def load_all_candidates(candidates_dir: Path) -> list[Candidate]:
    """Load all candidates, sorted by numeric ID (temporal order)."""
    candidates = []
    for entry in candidates_dir.iterdir():
        try:
            if entry.is_dir():
                # New structure: candidates/{id}/profile.yaml
                profile = entry / "profile.yaml"
                if profile.exists():
                    candidates.append(load_candidate_yaml(profile))
            elif entry.suffix == ".yaml" and not entry.name.endswith(".bak"):
                # Old structure: candidates/{id}.yaml
                candidates.append(load_candidate_yaml(entry))
        except Exception as e:
            logger.warning("Failed to load %s: %s", entry, e)
    candidates.sort(key=lambda c: c.id)
    return candidates
