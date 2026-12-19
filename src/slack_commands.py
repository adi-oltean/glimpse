"""Slack command poller.

Polls the DM channel for user messages and executes pipeline commands.
Runs as a background thread in run_pipeline.py.

Commands:
  stop              — stop all pipeline stages
  stop <stage>      — stop one stage
  start / go        — clear all stops
  start <stage>     — clear one stage stop
  pause <stage> <id> — pause stage after candidate ID
  unpause           — clear all pauses
  status            — show pipeline status summary
  spend             — show cost summary
"""

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv

from src.config import DEMO_MODE, LOGS_DIR, PROJECT_ROOT, GLIMPSE_DATA_DIR

logger = logging.getLogger(__name__)

if not DEMO_MODE:
    load_dotenv(PROJECT_ROOT / ".env", override=True)
SLACK_TOKEN = "" if DEMO_MODE else os.getenv("SLACK_BOT_TOKEN", "")
SLACK_USER_ID = "" if DEMO_MODE else os.getenv("SLACK_USER_ID", "")

POLL_INTERVAL = 5  # seconds


def _headers():
    return {"Authorization": f"Bearer {SLACK_TOKEN}"}


def _get_dm_channel() -> str:
    """Open/get the DM channel with the user."""
    r = httpx.post("https://slack.com/api/conversations.open",
                   headers=_headers(), json={"users": SLACK_USER_ID}, timeout=10)
    return r.json().get("channel", {}).get("id", "")


def _reply(channel: str, text: str) -> None:
    httpx.post("https://slack.com/api/chat.postMessage",
               headers=_headers(), json={"channel": channel, "text": text}, timeout=10)


def _handle_command(text: str) -> str:
    """Parse and execute a command. Returns response text."""
    from src.shutdown import request_stop, clear_stop, clear_pause, should_stop, get_pause_boundary

    parts = text.strip().lower().split()
    if not parts:
        return ""

    cmd = parts[0]

    if cmd == "stop":
        if len(parts) > 1:
            stage = parts[1]
            request_stop("slack", stage=stage)
            return f"Stopped `{stage}`"
        else:
            request_stop("slack")
            return "Stopped all stages"

    elif cmd in ("start", "go"):
        if len(parts) > 1:
            stage = parts[1]
            clear_stop(stage)
            return f"Resumed `{stage}`"
        else:
            clear_stop()
            clear_pause()
            return "Resumed all stages, cleared all pauses"

    elif cmd == "pause":
        if len(parts) >= 3:
            stage = parts[1]
            try:
                cid = int(parts[2])
                pause_file = GLIMPSE_DATA_DIR / f".pause.{stage}.after_{cid}"
                pause_file.write_text("slack\n")
                return f"Paused `{stage}` after candidate {cid}"
            except ValueError:
                return f"Invalid candidate ID: {parts[2]}"
        else:
            return "Usage: `pause <stage> <candidate_id>`"

    elif cmd == "unpause":
        if len(parts) > 1:
            clear_pause(parts[1])
            return f"Unpaused `{parts[1]}`"
        else:
            clear_pause()
            return "Cleared all pauses"

    elif cmd == "status":
        from src.statedb_client import get_status
        computed = get_status()
        lines = []
        for sname, s in computed.get("stages", {}).items():
            done = s.get("done", 0)
            total = s.get("total", 0)
            pct = round(done / total * 100) if total > 0 else 0
            remaining = s.get("remaining", 0)
            stopped = should_stop(sname)
            paused = get_pause_boundary(sname)
            flags = []
            if stopped: flags.append("STOPPED")
            if paused: flags.append(f"paused@{paused}")
            flag_str = f" [{', '.join(flags)}]" if flags else ""
            lines.append(f"`{sname}` {pct}% ({done}/{total}, {remaining} remaining){flag_str}")
        return "\n".join(lines) if lines else "No status data"

    elif cmd == "spend":
        cumulative = 0.0
        daily = 0.0
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        usage_dir = LOGS_DIR / "usage"
        if usage_dir.exists():
            for lp in usage_dir.glob("*.jsonl"):
                with open(lp) as f:
                    for line in f:
                        try:
                            cost = json.loads(line).get("estimated_cost_usd", 0)
                            cumulative += cost
                            if lp.stem == today_str:
                                daily += cost
                        except Exception:
                            pass
        return f"Today: *${daily:.2f}* | Cumulative: *${cumulative:.2f}*"

    elif cmd == "help":
        return (
            "*Commands:*\n"
            "`stop` — stop all stages\n"
            "`stop <stage>` — stop one stage\n"
            "`start` / `go` — resume all\n"
            "`start <stage>` — resume one stage\n"
            "`pause <stage> <id>` — pause after candidate ID\n"
            "`unpause` — clear all pauses\n"
            "`status` — pipeline status\n"
            "`spend` — cost summary\n"
            "`help` — this message"
        )

    return ""


def run_poller():
    """Poll Slack DM for commands. Runs in a background thread."""
    if not SLACK_TOKEN or not SLACK_USER_ID:
        logger.warning("Slack not configured, command poller disabled")
        return

    channel = _get_dm_channel()
    if not channel:
        logger.warning("Could not open Slack DM channel")
        return

    logger.info("Slack command poller started (channel=%s)", channel)
    last_ts = str(time.time())  # only process messages after startup

    while True:
        try:
            r = httpx.get("https://slack.com/api/conversations.history",
                         headers=_headers(),
                         params={"channel": channel, "limit": 5, "oldest": last_ts},
                         timeout=10)
            data = r.json()

            for msg in reversed(data.get("messages", [])):
                # Skip bot's own messages
                if msg.get("bot_id") or msg.get("subtype"):
                    last_ts = msg["ts"]
                    continue

                text = msg.get("text", "").strip()
                last_ts = msg["ts"]

                if not text:
                    continue

                logger.info("Slack command: %s", text)
                response = _handle_command(text)
                if response:
                    _reply(channel, response)

        except Exception as e:
            logger.debug("Slack poll error: %s", e)

        time.sleep(POLL_INTERVAL)


def start_poller_thread() -> threading.Thread:
    """Start the Slack command poller as a daemon thread."""
    t = threading.Thread(target=run_poller, name="slack-commands", daemon=True)
    t.start()
    return t
