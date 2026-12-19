"""User feedback on agent evaluation scores.

Stores corrections and comments on individual agent scoring dimensions.
Used to identify agent miscalibration and inform prompt tuning.
"""

import logging
from datetime import datetime, timezone
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from src.config import GLIMPSE_DATA_DIR

logger = logging.getLogger(__name__)

AGENT_FEEDBACK_DIR = GLIMPSE_DATA_DIR / "agent-feedback"


class DimensionFeedback(BaseModel):
    dimension: str
    agent_score: float
    user_score: float
    comment: str = ""
    timestamp: str = ""


class AgentFeedback(BaseModel):
    candidate_id: int
    agent_name: str
    feedbacks: list[DimensionFeedback] = Field(default_factory=list)
    overall_agent_score: float | None = None
    overall_user_score: float | None = None
    overall_comment: str = ""


def _feedback_path(candidate_id: int, agent_name: str) -> Path:
    return AGENT_FEEDBACK_DIR / str(candidate_id) / f"{agent_name}.yaml"


def load_feedback(candidate_id: int, agent_name: str) -> AgentFeedback:
    path = _feedback_path(candidate_id, agent_name)
    if path.exists():
        with open(path) as f:
            data = yaml.safe_load(f)
        if data:
            return AgentFeedback(**data)
    return AgentFeedback(candidate_id=candidate_id, agent_name=agent_name)


def save_feedback(fb: AgentFeedback) -> None:
    path = _feedback_path(fb.candidate_id, fb.agent_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        yaml.dump(fb.model_dump(mode="json"), f, default_flow_style=False, sort_keys=False)


def set_dimension_feedback(
    candidate_id: int,
    agent_name: str,
    dimension: str,
    agent_score: float,
    user_score: float,
    comment: str = "",
) -> DimensionFeedback:
    fb = load_feedback(candidate_id, agent_name)

    # Update existing or append new
    found = False
    for df in fb.feedbacks:
        if df.dimension == dimension:
            df.user_score = user_score
            df.comment = comment
            df.agent_score = agent_score
            df.timestamp = datetime.now(timezone.utc).isoformat()
            found = True
            break

    if not found:
        fb.feedbacks.append(DimensionFeedback(
            dimension=dimension,
            agent_score=agent_score,
            user_score=user_score,
            comment=comment,
            timestamp=datetime.now(timezone.utc).isoformat(),
        ))

    save_feedback(fb)
    logger.info(
        "Feedback for %d/%s/%s: agent=%.1f user=%.1f %s",
        candidate_id, agent_name, dimension, agent_score, user_score, comment[:50],
    )
    return fb.feedbacks[-1] if not found else next(d for d in fb.feedbacks if d.dimension == dimension)


def set_overall_feedback(
    candidate_id: int,
    agent_name: str,
    agent_score: float,
    user_score: float,
    comment: str = "",
) -> AgentFeedback:
    fb = load_feedback(candidate_id, agent_name)
    fb.overall_agent_score = agent_score
    fb.overall_user_score = user_score
    fb.overall_comment = comment
    save_feedback(fb)
    return fb


def delete_feedback(candidate_id: int, agent_name: str) -> None:
    """Delete all feedback for a specific agent on a candidate."""
    path = _feedback_path(candidate_id, agent_name)
    if path.exists():
        path.unlink()
        logger.info("Deleted feedback for %d/%s", candidate_id, agent_name)


def load_all_feedback_for_candidate(candidate_id: int) -> dict[str, AgentFeedback]:
    """Load all agent feedback for a candidate."""
    cdir = AGENT_FEEDBACK_DIR / str(candidate_id)
    if not cdir.exists():
        return {}
    result = {}
    for path in cdir.glob("*.yaml"):
        try:
            with open(path) as f:
                data = yaml.safe_load(f)
            if data:
                fb = AgentFeedback(**data)
                result[fb.agent_name] = fb
        except Exception:
            pass
    return result
