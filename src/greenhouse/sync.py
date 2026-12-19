"""Greenhouse candidate sync orchestrator."""

import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import yaml
from pydantic import BaseModel

from src.config import (
    CANDIDATES_DIR,
    GLIMPSE_DATA_DIR,
    JobConfig,
    get_greenhouse_config,
    load_job_configs,
)
from src.greenhouse.auth import GreenhouseAuth
from src.greenhouse.client import GreenhouseClient
# update_stage removed — StateDB is the source of truth
from src.models.candidate import (
    Application,
    ApplicationStatus,
    Attachment,
    Candidate,
    load_candidate_yaml,
    save_candidate_yaml,
)

logger = logging.getLogger(__name__)

SYNC_STATE_PATH = GLIMPSE_DATA_DIR / ".sync_state.yaml"


class SyncState(BaseModel):
    last_synced: dict[str, str] = {}
    last_run: str | None = None


def load_sync_state() -> SyncState:
    if SYNC_STATE_PATH.exists():
        with open(SYNC_STATE_PATH) as f:
            data = yaml.safe_load(f)
        if data:
            return SyncState(**data)
    return SyncState()


def save_sync_state(state: SyncState) -> None:
    SYNC_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(SYNC_STATE_PATH, "w") as f:
        yaml.dump(state.model_dump(mode="json"), f, default_flow_style=False)


def _parse_application(
    app_data: dict, rejection_details: dict[int, dict] | None = None
) -> Application:
    status_raw = app_data.get("status", "in_process")
    try:
        status = ApplicationStatus(status_raw)
    except ValueError:
        status = ApplicationStatus.IN_PROCESS

    rejected_at = None
    rejected_by = None
    rejection_reason = None

    if rejection_details and app_data["id"] in rejection_details:
        rd = rejection_details[app_data["id"]]
        rejected_at = rd.get("rejected_at")
        rejected_by = rd.get("rejected_by_name")
    elif app_data.get("rejected_at"):
        rejected_at = app_data["rejected_at"]

    return Application(
        id=app_data["id"],
        job_id=app_data.get("job_id", 0),
        stage_name=app_data.get("stage_name"),
        status=status,
        created_at=app_data.get("created_at"),
        updated_at=app_data.get("updated_at"),
        rejected_at=rejected_at,
        rejected_by=rejected_by,
        rejection_reason=rejection_reason,
    )


def _parse_attachment(att_data: dict) -> Attachment:
    return Attachment(
        id=att_data["id"],
        filename=att_data.get("filename", f"attachment_{att_data['id']}"),
    )


def merge_candidate(
    existing: Candidate | None,
    gh_candidate: dict,
    applications: list[dict],
    attachments: list[dict],
    rejection_details: dict[int, dict] | None = None,
) -> Candidate:
    """Merge GH API data into a Candidate, preserving local enrichments."""
    emails = gh_candidate.get("email_addresses", [])
    email = emails[0].get("value") if emails else None
    phones = gh_candidate.get("phone_numbers", [])
    phone = phones[0].get("value") if phones else None

    candidate_id = gh_candidate["id"]
    gh_url = f"https://app8.greenhouse.io/people/{candidate_id}"

    if rejection_details is None:
        rejection_details = {}
    parsed_apps = [_parse_application(a, rejection_details) for a in applications]
    parsed_atts = [_parse_attachment(a) for a in attachments]

    # Preserve local_path from existing attachments
    if existing:
        existing_att_map = {a.id: a.local_path for a in existing.attachments}
        for att in parsed_atts:
            if att.id in existing_att_map:
                att.local_path = existing_att_map[att.id]

    now = datetime.now(timezone.utc)

    if existing:
        # Update GH-sourced fields, preserve local enrichments
        existing.first_name = gh_candidate.get("first_name", existing.first_name)
        existing.last_name = gh_candidate.get("last_name", existing.last_name)
        existing.email = email or existing.email
        existing.phone = phone or existing.phone
        existing.company = gh_candidate.get("company") or existing.company
        existing.title = gh_candidate.get("title") or existing.title
        existing.applications = parsed_apps
        existing.attachments = parsed_atts
        existing.tags = gh_candidate.get("tags", existing.tags)
        existing.greenhouse_url = gh_url
        existing.synced_at = now
        return existing
    else:
        return Candidate(
            id=candidate_id,
            first_name=gh_candidate.get("first_name", ""),
            last_name=gh_candidate.get("last_name", ""),
            email=email,
            phone=phone,
            company=gh_candidate.get("company"),
            title=gh_candidate.get("title"),
            applications=parsed_apps,
            attachments=parsed_atts,
            tags=gh_candidate.get("tags", []),
            greenhouse_url=gh_url,
            synced_at=now,
        )


async def download_resumes(
    client: GreenhouseClient,
    candidate: Candidate,
    attachment_urls: dict[int, str],
) -> Candidate:
    """Download resume attachments that don't have a local copy."""
    from src.candidate_paths import candidate_dir
    cdir = candidate_dir(candidate.id)

    for att in candidate.attachments:
        if att.local_path:
            # Check if CV already exists in candidate dir
            ext = Path(att.local_path).suffix
            new_path = cdir / f"cv{ext}"
            if new_path.exists():
                continue

        url = attachment_urls.get(att.id)
        if not url:
            continue

        ext = Path(att.filename).suffix or ".pdf"
        dest = cdir / f"cv{ext}"
        try:
            await client.download_attachment(url, dest)
            att.local_path = str(dest.relative_to(dest.parent.parent.parent))
        except Exception as e:
            logger.warning(
                "Failed to download attachment %d for candidate %d: %s",
                att.id,
                candidate.id,
                e,
            )

    return candidate


async def sync_job(
    client: GreenhouseClient,
    job_config: JobConfig,
    sync_state: SyncState,
) -> list[int]:
    """Sync all candidates for a job config."""
    all_candidate_ids: set[int] = set()
    all_applications: list[dict] = []

    for job_id in job_config.greenhouse_job_ids:
        logger.info("Fetching applications for job %d (%s)", job_id, job_config.name)
        apps = await client.get_applications_by_job(job_id)
        all_applications.extend(apps)
        for app in apps:
            cid = app.get("candidate_id")
            if cid:
                all_candidate_ids.add(cid)

    if not all_candidate_ids:
        logger.info("No candidates found for %s", job_config.name)
        return []

    logger.info(
        "Fetching %d candidates for %s", len(all_candidate_ids), job_config.name
    )
    candidates_data = await client.get_candidates_by_ids(list(all_candidate_ids))

    logger.info("Fetching attachments for %d candidates", len(all_candidate_ids))
    attachments_data = await client.get_attachments(list(all_candidate_ids))

    # Group by candidate_id
    apps_by_candidate: dict[int, list[dict]] = defaultdict(list)
    for app in all_applications:
        cid = app.get("candidate_id")
        if cid:
            apps_by_candidate[cid].append(app)

    atts_by_candidate: dict[int, list[dict]] = defaultdict(list)
    att_urls: dict[int, str] = {}
    for att in attachments_data:
        cid = att.get("candidate_id")
        if cid:
            atts_by_candidate[cid].append(att)
        att_urls[att["id"]] = att.get("url", "")

    # Fetch rejection details for rejected applications
    rejected_app_ids = [
        a["id"] for a in all_applications if a.get("status") == "rejected"
    ]
    rejection_details: dict[int, dict] = {}
    if rejected_app_ids:
        logger.info("Fetching rejection details for %d applications", len(rejected_app_ids))
        rej_data = await client.get_rejection_details(rejected_app_ids)
        for rd in rej_data:
            rejection_details[rd["application_id"]] = rd

        # Resolve user names for rejected_by_id
        user_ids = list({
            rd["rejected_by_id"] for rd in rej_data if rd.get("rejected_by_id")
        })
        if user_ids:
            users_data = await client.get_users_by_ids(user_ids)
            user_map = {u["id"]: u.get("name", f"User {u['id']}") for u in users_data}
            for rd in rej_data:
                uid = rd.get("rejected_by_id")
                if uid and uid in user_map:
                    rd["rejected_by_name"] = user_map[uid]

    synced_ids: list[int] = []
    for gh_candidate in candidates_data:
        from src.shutdown import should_stop
        if should_stop("sync"):
            logger.info("Graceful stop requested, exiting sync for %s", job_config.name)
            break

        cid = gh_candidate["id"]
        try:
            import time as _time
            _sync_start = _time.time()
            from src.candidate_paths import profile_path, candidate_dir
            candidate_dir(cid)  # ensure directory exists
            yaml_path = profile_path(cid)
            existing = None
            if yaml_path.exists():
                try:
                    existing = load_candidate_yaml(yaml_path)
                except Exception:
                    pass

            candidate = merge_candidate(
                existing,
                gh_candidate,
                apps_by_candidate.get(cid, []),
                atts_by_candidate.get(cid, []),
                rejection_details=rejection_details,
            )

            candidate = await download_resumes(client, candidate, att_urls)
            save_candidate_yaml(candidate, yaml_path)
            synced_ids.append(cid)
            from src.stage_log import log_activity
            log_activity("sync", cid, duration_ms=(_time.time() - _sync_start) * 1000)
        except Exception as e:
            logger.error("Failed to sync candidate %d: %s", cid, e)

    now_iso = datetime.now(timezone.utc).isoformat()
    sync_state.last_synced[job_config.name] = now_iso

    logger.info("Synced %d candidates for %s", len(synced_ids), job_config.name)
    return synced_ids


async def run_sync() -> None:
    """Main sync entry point."""
    gh_config = get_greenhouse_config()
    job_configs = load_job_configs()

    if not job_configs:
        logger.warning("No job configs with greenhouse_job_ids found, nothing to sync")
        return

    auth = GreenhouseAuth(
        client_id=gh_config.client_id,
        client_secret=gh_config.client_secret,
        auth_url=gh_config.auth_url,
    )
    client = GreenhouseClient(auth, base_url=gh_config.api_base_url)

    sync_state = load_sync_state()
    total_synced = 0

    try:
        for ji, job_config in enumerate(job_configs):
            from src.shutdown import should_stop
            if should_stop("sync"):
                logger.info("Graceful stop requested, exiting sync")
                break

            try:
                logger.info("Syncing %s", job_config.name)
                synced = await sync_job(client, job_config, sync_state)
                total_synced += len(synced)
            except Exception as e:
                logger.error("Failed to sync job %s: %s", job_config.name, e)

        sync_state.last_run = datetime.now(timezone.utc).isoformat()
        save_sync_state(sync_state)
        logger.info("Sync complete: %d candidates synced", total_synced)
    finally:
        await client.close()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(run_sync())
