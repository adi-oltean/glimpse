"""Performance logging for API requests.

Logs slow requests to a persistent file for debugging.
"""

import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.config import GLIMPSE_DATA_DIR

logger = logging.getLogger(__name__)

PERF_LOG_FILE = GLIMPSE_DATA_DIR / ".perf_log.yaml"
SLOW_THRESHOLD_MS = 100  # Log anything slower than 100ms


def log_slow_request(endpoint: str, duration_ms: float, details: str = "") -> None:
    """Append a slow request entry to the perf log."""
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "endpoint": endpoint,
        "duration_ms": round(duration_ms, 1),
        "details": details,
    }
    logger.warning("SLOW REQUEST: %s took %.0fms - %s", endpoint, duration_ms, details)

    # Append to log file (keep last 200 entries)
    entries = load_perf_log()
    entries.append(entry)
    entries = entries[-200:]

    PERF_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(PERF_LOG_FILE, "w") as f:
        yaml.dump(entries, f, default_flow_style=False)


def load_perf_log() -> list[dict]:
    if PERF_LOG_FILE.exists():
        try:
            with open(PERF_LOG_FILE) as f:
                data = yaml.safe_load(f)
            return data if isinstance(data, list) else []
        except Exception:
            return []
    return []
