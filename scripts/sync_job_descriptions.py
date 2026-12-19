"""Sync job descriptions from Greenhouse Harvest v1 API and save as markdown.

Uses GREENHOUSE_HARVEST_CLIENT_SECRET from .env as the Harvest API key
with basic auth. Skips unchanged JDs by comparing GH updated_at timestamps.

Usage: python scripts/sync_job_descriptions.py
"""

import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
from src.config import DEMO_MODE, load_job_configs, GLIMPSE_CONFIGS_DIR

if not DEMO_MODE:
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

JOBS_DIR = GLIMPSE_CONFIGS_DIR / "jobs"


def fetch_job_description(api_key: str, job_id: int) -> tuple[str, str]:
    """Fetch job description from Greenhouse Harvest v1 API.

    Returns (html_content, updated_at). Uses basic auth with API key.
    """
    import httpx

    # Try jobs endpoint (has content field for some jobs)
    try:
        resp = httpx.get(
            f"https://harvest.greenhouse.io/v1/jobs/{job_id}",
            auth=(api_key, ""),
            timeout=30,
        )
        if resp.status_code == 200:
            data = resp.json()
            updated_at = data.get("updated_at", "")
            content = data.get("content", "")
            if content:
                return content, updated_at
            # No content on job — try job_post
    except Exception as e:
        logger.warning("Failed to fetch job %d: %s", job_id, e)

    # Try job_post endpoint (has the full posting HTML)
    try:
        resp = httpx.get(
            f"https://harvest.greenhouse.io/v1/jobs/{job_id}/job_post",
            auth=(api_key, ""),
            timeout=30,
        )
        if resp.status_code == 200:
            data = resp.json()
            return data.get("content", ""), data.get("updated_at", "")
    except Exception as e:
        logger.warning("Fallback job_post fetch failed for job %d: %s", job_id, e)

    return "", ""


def html_to_markdown(html: str) -> str:
    """Convert HTML to markdown."""
    import re
    import html as html_mod

    text = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.DOTALL)
    text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.DOTALL)

    for i in range(6, 0, -1):
        text = re.sub(rf'<h{i}[^>]*>(.*?)</h{i}>', rf'{"#" * i} \1\n', text, flags=re.DOTALL)

    text = re.sub(r'<strong[^>]*>(.*?)</strong>', r'**\1**', text, flags=re.DOTALL)
    text = re.sub(r'<b[^>]*>(.*?)</b>', r'**\1**', text, flags=re.DOTALL)
    text = re.sub(r'<em[^>]*>(.*?)</em>', r'*\1*', text, flags=re.DOTALL)
    text = re.sub(r'<i[^>]*>(.*?)</i>', r'*\1*', text, flags=re.DOTALL)

    text = re.sub(r'<li[^>]*>(.*?)</li>', r'- \1\n', text, flags=re.DOTALL)
    text = re.sub(r'<[uo]l[^>]*>', '\n', text)
    text = re.sub(r'</[uo]l>', '\n', text)

    text = re.sub(r'<br\s*/?>', '\n', text)
    text = re.sub(r'<p[^>]*>(.*?)</p>', r'\1\n\n', text, flags=re.DOTALL)
    text = re.sub(r'<div[^>]*>(.*?)</div>', r'\1\n', text, flags=re.DOTALL)

    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    text = html_mod.unescape(text)

    # Strip sections irrelevant to candidate evaluation
    for heading in ["Compensation and Benefits", "Compensation & Benefits",
                     "Benefits", "Salary", "Perks"]:
        pattern = rf'(^|\n)##\s*{re.escape(heading)}.*'
        text = re.sub(pattern, '', text, flags=re.DOTALL | re.IGNORECASE)

    return text.strip()


def main():
    import yaml

    if DEMO_MODE:
        sys.exit("Live job sync disabled for generated examples")
    api_key = os.getenv("GREENHOUSE_HARVEST_CLIENT_SECRET", "")
    if not api_key:
        logger.error("GREENHOUSE_HARVEST_CLIENT_SECRET not set in .env")
        return

    job_configs = load_job_configs()
    logger.info("Found %d job configs", len(job_configs))

    state_path = JOBS_DIR / ".jd_sync_state.yaml"
    sync_state = {}
    if state_path.exists():
        sync_state = yaml.safe_load(state_path.read_text()) or {}

    changed = 0
    for jc in job_configs:
        if not jc.greenhouse_job_ids:
            continue

        job_id = jc.greenhouse_job_ids[0]
        html, updated_at = fetch_job_description(api_key, job_id)

        # Skip if unchanged since last sync
        last_updated = sync_state.get(jc.name, {}).get("updated_at", "")
        if updated_at and updated_at == last_updated:
            logger.debug("JD '%s' unchanged, skipping", jc.name)
            continue

        if not html:
            logger.warning("No description found for '%s' (job_id=%d)", jc.name, job_id)
            continue

        md = html_to_markdown(html)
        if not md:
            logger.warning("Empty markdown for '%s'", jc.name)
            continue

        md_path = JOBS_DIR / f"{jc.name}.md"
        md_path.write_text(md)
        logger.info("JD '%s' updated: %d chars", jc.name, len(md))

        # Update job YAML with jd_path and updated_at
        yaml_path = JOBS_DIR / f"{jc.name}.yaml"
        if yaml_path.exists():
            data = yaml.safe_load(yaml_path.read_text()) or {}
            data["jd_path"] = f"jobs/{jc.name}.md"
            data["jd_updated_at"] = updated_at
            yaml_path.write_text(yaml.dump(data, default_flow_style=False, sort_keys=False))

        sync_state[jc.name] = {"updated_at": updated_at, "synced_at": datetime.now(timezone.utc).isoformat()}
        changed += 1

    state_path.write_text(yaml.dump(sync_state, default_flow_style=False))
    if changed:
        logger.info("JD sync: %d jobs updated", changed)
    else:
        logger.info("JD sync: all jobs up to date")


if __name__ == "__main__":
    main()
