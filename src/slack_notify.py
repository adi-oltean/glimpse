"""Slack notifications for pipeline events.

Sends DMs to a specific user for important events:
- API credit usage alerts (50%, 80%, 100% of daily limit)
- Pipeline errors/failures

Alerts are persisted to disk so they fire once per day, not per subprocess.
"""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv

from src.config import DEMO_MODE, PROJECT_ROOT, GLIMPSE_DATA_DIR

logger = logging.getLogger(__name__)

ALERT_STATE_PATH = GLIMPSE_DATA_DIR / ".slack_alert_state.json"


def _get_config():
    if DEMO_MODE:
        return "", ""
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    return os.getenv("SLACK_BOT_TOKEN", ""), os.getenv("SLACK_USER_ID", "")


def _send_dm(text: str) -> bool:
    """Send a DM to the configured Slack user."""
    token, user_id = _get_config()
    if not token or not user_id:
        return False

    try:
        resp = httpx.post(
            "https://slack.com/api/chat.postMessage",
            headers={"Authorization": f"Bearer {token}"},
            json={"channel": user_id, "text": text},
            timeout=10,
        )
        data = resp.json()
        if not data.get("ok"):
            logger.error("Slack API error: %s", data.get("error"))
            return False
        return True
    except Exception as e:
        logger.error("Slack send failed: %s", e)
        return False


def _load_alert_state() -> dict:
    """Load persisted alert state. Resets daily."""
    try:
        if ALERT_STATE_PATH.exists():
            data = json.loads(ALERT_STATE_PATH.read_text())
            if data.get("date") == datetime.now(timezone.utc).strftime("%Y-%m-%d"):
                return data
    except Exception:
        pass
    return {"date": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "thresholds": [], "marks": []}


def _save_alert_state(state: dict) -> None:
    try:
        ALERT_STATE_PATH.write_text(json.dumps(state))
    except Exception:
        pass


def _get_daily_cost() -> float:
    """Get actual daily total from usage logs (not session estimate)."""
    try:
        from src.llm import get_daily_summary
        summary = get_daily_summary()
        return summary.get("total_cost", 0)
    except Exception:
        return 0


def notify_credit_alert(session_cost: float, daily_limit: float = 50.0) -> None:
    """Alert when daily API spend crosses a threshold. Each threshold fires once per day."""
    daily_cost = _get_daily_cost()
    if daily_cost <= 0:
        return

    state = _load_alert_state()
    fired_thresholds = set(state.get("thresholds", []))
    fired_marks = set(state.get("marks", []))
    changed = False

    from src.llm import BACKEND
    backend_label = "Anthropic API (pay-per-token)" if BACKEND == "api" else "Claude Code CLI (Max subscription)"

    # Alert on $100 increments of cumulative spend (all-time from logs)
    try:
        from src.llm import USAGE_DIR
        cumulative = 0.0
        if USAGE_DIR.exists():
            for log_path in USAGE_DIR.glob("*.jsonl"):
                with open(log_path) as f:
                    for line in f:
                        try:
                            cumulative += json.loads(line).get("estimated_cost_usd", 0)
                        except Exception:
                            pass
    except Exception:
        cumulative = daily_cost

    mark = int(cumulative / 100) * 100
    if mark > 0 and mark not in fired_marks:
        fired_marks.add(mark)
        changed = True
        _send_dm(
            f":moneybag: *Glimpse pipeline*: Cumulative spend crossed *${mark}*\n"
            f"Backend: {backend_label} | Today: ${daily_cost:.2f} | Total: ${cumulative:.2f}"
        )

    if changed:
        state["thresholds"] = list(fired_thresholds)
        state["marks"] = list(fired_marks)
        _save_alert_state(state)


def notify_cli_extra_usage_warning() -> None:
    """Warn if CLI backend is being used."""
    _send_dm(
        ":rotating_light: *Glimpse pipeline*: WARNING — CLI backend is active. "
        "Extra usage charges have ~50K token overhead per call. "
        "Switch to API backend to avoid this."
    )


def notify_pipeline_error(stage: str, error: str) -> None:
    """Alert on pipeline stage failure."""
    _send_dm(f":x: *Glimpse pipeline* `{stage}` failed:\n```{error[:500]}```")


def notify_rate_limit() -> None:
    """Alert when API rate limited."""
    _send_dm(f":hourglass_flowing_sand: *Glimpse pipeline*: API rate limited — sleeping 60s")
