"""Index candidates from YAML into Typesense."""

import logging
from pathlib import Path

import typesense

from src.config import CANDIDATES_DIR, load_job_configs
from src.candidate_paths import get_resume_text as _get_resume_text_by_id
from src.models.candidate import (
    Candidate,
    CandidateSearchDoc,
    load_all_candidates,
)
from src.search.typesense_client import (
    get_typesense_client,
    recreate_collection,
)
# pipeline_status removed — StateDB owns status

logger = logging.getLogger(__name__)


def _build_job_category_map(job_configs: list | None = None) -> dict[int, str]:
    if not job_configs:
        return {}
    mapping = {}
    for jc in job_configs:
        for jid in jc.greenhouse_job_ids:
            mapping[jid] = jc.category
    return mapping


def _get_resume_text(candidate: Candidate) -> str:
    """Get resume text for indexing."""
    return _get_resume_text_by_id(candidate.id)


def candidate_to_document(
    candidate: Candidate,
    job_category_map: dict[int, str] | None = None,
    resume_text: str = "",
) -> dict:
    doc = CandidateSearchDoc.from_candidate(candidate, job_category_map)
    if resume_text:
        doc.resume_text = resume_text
    d = doc.model_dump()
    # Global composite_score and tier are banned — removed from schema.
    # Per-crew scores are added by incremental_index from state.yaml.
    d.pop("composite_score", None)
    d.pop("tier", None)
    return d


def index_candidate(
    client: typesense.Client,
    candidate: Candidate,
    job_category_map: dict[int, str] | None = None,
) -> None:
    resume_text = _get_resume_text(candidate)
    doc = candidate_to_document(candidate, job_category_map, resume_text)
    client.collections["candidates"].documents.upsert(doc)


def index_candidates(
    client: typesense.Client,
    candidates: list[Candidate],
    job_category_map: dict[int, str] | None = None,
) -> int:
    if not candidates:
        return 0

    total = len(candidates)
    logger.info("Rehydration: extracting resumes for %d candidates...", total)

    documents = []
    for i, c in enumerate(candidates):
        if i % 200 == 0:
            logger.info("Extracting resumes: %d/%d", i, total)
            logger.info("Rehydration: extracting resumes %d/%d", i, total)
        resume_text = _get_resume_text(c)
        documents.append(candidate_to_document(c, job_category_map, resume_text))

    logger.info("Rehydration: importing %d docs into Typesense...", total)

    BATCH_SIZE = 100
    success_count = 0
    for start in range(0, len(documents), BATCH_SIZE):
        batch = documents[start : start + BATCH_SIZE]
        logger.info(
            "Importing batch %d-%d of %d into Typesense...",
            start, start + len(batch), len(documents),
        )
        results = client.collections["candidates"].documents.import_(
            batch, {"action": "upsert"}
        )
        for i, result in enumerate(results):
            if isinstance(result, dict) and result.get("success") is False:
                logger.warning(
                    "Failed to index candidate %s: %s",
                    batch[i].get("id"),
                    result.get("error"),
                )
            else:
                success_count += 1

    logger.info("Rehydration: indexed %d/%d", success_count, total)
    return success_count


def rehydrate(candidates_dir: Path | None = None) -> int:
    if candidates_dir is None:
        candidates_dir = CANDIDATES_DIR

    client = get_typesense_client(timeout=600)
    recreate_collection(client)

    candidates = load_all_candidates(candidates_dir)
    if not candidates:
        logger.info("No candidates found in %s", candidates_dir)
        return 0

    job_configs = load_job_configs()
    job_category_map = _build_job_category_map(job_configs)

    count = index_candidates(client, candidates, job_category_map)
    logger.info("Indexed %d/%d candidates into Typesense", count, len(candidates))
    return count
