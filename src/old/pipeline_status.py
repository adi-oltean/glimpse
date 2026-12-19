"""Pipeline status tracker.

Workers write status updates to a shared YAML file.
The web server reads it to display progress on the status page.
"""

import logging
from datetime import datetime, timezone
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from src.config import GLIMPSE_DATA_DIR

logger = logging.getLogger(__name__)

STATUS_FILE = GLIMPSE_DATA_DIR / ".pipeline_status.yaml"


def _anonymize(text: str) -> str:
    """Anonymize names in status text. Keep IDs, mask names."""
    import re
    # Replace "Firstname Lastname" patterns but keep candidate IDs
    def mask_word(w):
        if w.isdigit() or len(w) <= 2:
            return w
        return w[0] + "***"
    # Only anonymize the current_item field content
    words = text.split()
    return " ".join(mask_word(w) for w in words)


class StageStatus(BaseModel):
    name: str
    state: str = "idle"  # idle | running | completed | failed
    progress: float = 0.0  # 0-100
    current_item: str = ""
    total_items: int = 0
    processed_items: int = 0
    failed_items: int = 0
    started_at: str | None = None
    completed_at: str | None = None
    last_error: str | None = None
    message: str = ""


class PipelineStatus(BaseModel):
    stages: dict[str, StageStatus] = Field(default_factory=dict)
    last_updated: str | None = None


def load_status() -> PipelineStatus:
    if STATUS_FILE.exists():
        try:
            with open(STATUS_FILE) as f:
                data = yaml.safe_load(f)
            if data:
                return PipelineStatus(**data)
        except Exception:
            pass
    return PipelineStatus()


def save_status(status: PipelineStatus) -> None:
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    status.last_updated = datetime.now(timezone.utc).isoformat()
    with open(STATUS_FILE, "w") as f:
        yaml.dump(status.model_dump(mode="json"), f, default_flow_style=False)


def update_stage(
    stage_name: str,
    state: str | None = None,
    progress: float | None = None,
    current_item: str = "",
    total_items: int | None = None,
    processed_items: int | None = None,
    failed_items: int | None = None,
    message: str = "",
    error: str | None = None,
) -> None:
    """Update a pipeline stage's status."""
    ps = load_status()

    if stage_name not in ps.stages:
        ps.stages[stage_name] = StageStatus(name=stage_name)

    stage = ps.stages[stage_name]

    if state is not None:
        stage.state = state
        if state == "running" and not stage.started_at:
            stage.started_at = datetime.now(timezone.utc).isoformat()
        elif state in ("completed", "failed"):
            stage.completed_at = datetime.now(timezone.utc).isoformat()

    if total_items is not None:
        stage.total_items = total_items
    if processed_items is not None:
        stage.processed_items = processed_items
    if failed_items is not None:
        stage.failed_items = failed_items
    if progress is not None:
        stage.progress = progress
    elif stage.total_items > 0 and (stage.processed_items > 0 or stage.failed_items > 0):
        stage.progress = round((stage.processed_items + stage.failed_items) / stage.total_items * 100, 1)

    if current_item:
        stage.current_item = _anonymize(current_item)
    if message:
        stage.message = message
    if error:
        stage.last_error = error

    save_status(ps)
