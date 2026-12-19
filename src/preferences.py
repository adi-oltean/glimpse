"""User preference signals: like/dislike on resume sections.

Stores selections from the web UI that reference specific parts of
the candidate's MD resume. Used to learn what the user values.
"""

import logging
from datetime import datetime, timezone
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from src.config import GLIMPSE_DATA_DIR

logger = logging.getLogger(__name__)

PREFERENCES_DIR = GLIMPSE_DATA_DIR / "preferences"


class PreferenceSignal(BaseModel):
    selection: str  # The highlighted text
    section: str = ""  # MD section header context (e.g., "## Experience")
    signal: str  # "like" or "dislike"
    note: str = ""  # Optional user note
    timestamp: str = ""


class CandidatePreferences(BaseModel):
    candidate_id: int
    signals: list[PreferenceSignal] = Field(default_factory=list)


def _prefs_path(candidate_id: int) -> Path:
    return PREFERENCES_DIR / f"{candidate_id}.yaml"


def load_preferences(candidate_id: int) -> CandidatePreferences:
    path = _prefs_path(candidate_id)
    if path.exists():
        with open(path) as f:
            data = yaml.safe_load(f)
        if data:
            return CandidatePreferences(**data)
    return CandidatePreferences(candidate_id=candidate_id)


def save_preferences(prefs: CandidatePreferences) -> None:
    PREFERENCES_DIR.mkdir(parents=True, exist_ok=True)
    path = _prefs_path(prefs.candidate_id)
    with open(path, "w") as f:
        yaml.dump(prefs.model_dump(mode="json"), f, default_flow_style=False, sort_keys=False)


def add_signal(
    candidate_id: int,
    selection: str,
    signal: str,
    section: str = "",
    note: str = "",
) -> PreferenceSignal:
    prefs = load_preferences(candidate_id)
    entry = PreferenceSignal(
        selection=selection,
        section=section,
        signal=signal,
        note=note,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )
    prefs.signals.append(entry)
    save_preferences(prefs)
    logger.info("Added %s signal for candidate %d: %s", signal, candidate_id, selection[:50])
    return entry


def delete_signal(candidate_id: int, index: int) -> None:
    """Delete a preference signal by index."""
    prefs = load_preferences(candidate_id)
    if index < 0 or index >= len(prefs.signals):
        raise IndexError(f"Signal index {index} out of range")
    removed = prefs.signals.pop(index)
    save_preferences(prefs)
    logger.info("Deleted %s signal for candidate %d: %s", removed.signal, candidate_id, removed.selection[:50])


def get_all_signals(signal_type: str | None = None) -> list[dict]:
    """Get all signals across all candidates."""
    if not PREFERENCES_DIR.exists():
        return []
    signals = []
    for path in PREFERENCES_DIR.glob("*.yaml"):
        try:
            with open(path) as f:
                data = yaml.safe_load(f)
            if data:
                for s in data.get("signals", []):
                    if signal_type and s.get("signal") != signal_type:
                        continue
                    s["candidate_id"] = data["candidate_id"]
                    signals.append(s)
        except Exception:
            pass
    return signals
