"""Unified annotation system for candidate reviews.

All user interactions (likes, dislikes, comments, slider adjustments, flag notes)
are stored as annotations anchored to a specific element on the page.
Displayed as Word-style comment bubbles in the right margin.
"""

import logging
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import yaml
from pydantic import BaseModel, Field

from src.config import GLIMPSE_DATA_DIR

logger = logging.getLogger(__name__)

ANNOTATIONS_DIR = GLIMPSE_DATA_DIR / "annotations"


class Annotation(BaseModel):
    id: str = ""
    author: str = "reviewer"
    type: str = ""  # like, dislike, comment, score_adjust, flag_note
    anchor_type: str = ""  # resume_text, dimension, overall_score, red_flag
    anchor_ref: str = ""  # the selected text, dimension name, or flag index
    agent_name: str = ""  # for score/flag annotations
    value: str = ""  # comment text, or "7.2 → 4.0" for adjustments
    timestamp: str = ""


class CandidateAnnotations(BaseModel):
    candidate_id: int
    annotations: list[Annotation] = Field(default_factory=list)


def _path(candidate_id: int) -> Path:
    return ANNOTATIONS_DIR / f"{candidate_id}.yaml"


def load_annotations(candidate_id: int) -> CandidateAnnotations:
    path = _path(candidate_id)
    if path.exists():
        with open(path) as f:
            data = yaml.safe_load(f)
        if data:
            return CandidateAnnotations(**data)
    return CandidateAnnotations(candidate_id=candidate_id)


def save_annotations(ann: CandidateAnnotations) -> None:
    ANNOTATIONS_DIR.mkdir(parents=True, exist_ok=True)
    with open(_path(ann.candidate_id), "w") as f:
        yaml.dump(ann.model_dump(mode="json"), f, default_flow_style=False, sort_keys=False)


def add_annotation(
    candidate_id: int,
    type: str,
    anchor_type: str,
    anchor_ref: str,
    value: str = "",
    agent_name: str = "",
    author: str = "reviewer",
) -> Annotation:
    ann = load_annotations(candidate_id)
    entry = Annotation(
        id=uuid4().hex[:8],
        author=author,
        type=type,
        anchor_type=anchor_type,
        anchor_ref=anchor_ref,
        agent_name=agent_name,
        value=value,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )
    ann.annotations.append(entry)
    save_annotations(ann)
    return entry


def delete_annotation(candidate_id: int, annotation_id: str) -> bool:
    ann = load_annotations(candidate_id)
    before = len(ann.annotations)
    ann.annotations = [a for a in ann.annotations if a.id != annotation_id]
    if len(ann.annotations) < before:
        save_annotations(ann)
        return True
    return False
