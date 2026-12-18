"""Typesense client wrapper and per-crew collection schema."""

import logging

import typesense
from typesense.exceptions import ObjectAlreadyExists, ObjectNotFound

from src.config import TypesenseConfig, get_typesense_config

logger = logging.getLogger(__name__)


def collection_name(crew: str) -> str:
    """Collection name for a crew. e.g. 'v2-default' → 'candidates_v2_default'."""
    return f"candidates_{crew.replace('-', '_')}"


# Schema template — 'name' is set per-crew at creation time.
# Plain field names for scores/tiers (no crew prefix).
CANDIDATES_SCHEMA_FIELDS = [
    {"name": "first_name", "type": "string"},
    {"name": "last_name", "type": "string"},
    {"name": "full_name", "type": "string", "sort": True},
    {"name": "email", "type": "string", "optional": True},
    {"name": "company", "type": "string", "facet": True, "optional": True},
    {"name": "title", "type": "string", "optional": True},
    {"name": "headline", "type": "string", "optional": True},
    {"name": "schools", "type": "string[]", "facet": True, "optional": True},
    {"name": "companies", "type": "string[]", "facet": True, "optional": True},
    {"name": "skills", "type": "string[]", "facet": True, "optional": True},
    {"name": "tags", "type": "string[]", "facet": True, "optional": True},
    {"name": "job_ids", "type": "int32[]", "optional": True},
    {"name": "job_categories", "type": "string[]", "facet": True, "optional": True},
    {"name": "application_statuses", "type": "string[]", "facet": True, "optional": True},
    {"name": "status", "type": "string", "facet": True},
    {"name": "synced_at", "type": "int64", "optional": True},
    {"name": "applied_at", "type": "int64"},
    {"name": "rejected_at", "type": "int64", "optional": True},
    {"name": "index_hash", "type": "string", "optional": True},
    {"name": "searchable_text", "type": "string"},
    {"name": "resume_text", "type": "string", "optional": True},
    # Per-crew scores and tiers — plain names, crew context comes from the collection
    {"name": "eval_score", "type": "float", "optional": True},
    {"name": "screen_score", "type": "float", "optional": True},
    {"name": "prescreen_score", "type": "float", "optional": True},
    {"name": "eval_tier", "type": "string", "facet": True, "optional": True},
    {"name": "screen_tier", "type": "string", "facet": True, "optional": True},
    {"name": "prescreen_tier", "type": "string", "facet": True, "optional": True},
    # LLM judge 4-axis scores + confidences (plan 19)
    {"name": "judge_fit", "type": "float", "optional": True},
    {"name": "judge_smart", "type": "float", "optional": True},
    {"name": "judge_hardworking", "type": "float", "optional": True},
    {"name": "judge_trust", "type": "float", "optional": True},
    {"name": "judge_fit_conf", "type": "float", "optional": True},
    {"name": "judge_smart_conf", "type": "float", "optional": True},
    {"name": "judge_hardworking_conf", "type": "float", "optional": True},
    {"name": "judge_trust_conf", "type": "float", "optional": True},
]

# Legacy schema name for backward compat during migration
CANDIDATES_SCHEMA = {
    "name": "candidates",
    "fields": CANDIDATES_SCHEMA_FIELDS,
    "default_sorting_field": "applied_at",
}


def make_schema(crew: str) -> dict:
    """Create schema dict for a crew's collection."""
    return {
        "name": collection_name(crew),
        "fields": CANDIDATES_SCHEMA_FIELDS,
        "default_sorting_field": "applied_at",
    }


def get_typesense_client(config: TypesenseConfig | None = None, timeout: int = 10) -> typesense.Client:
    if config is None:
        config = get_typesense_config()
    return typesense.Client({
        "nodes": [{
            "host": config.host,
            "port": str(config.port),
            "protocol": config.protocol,
        }],
        "api_key": config.api_key,
        "connection_timeout_seconds": timeout,
    })


def get_typesense_config_safe() -> TypesenseConfig | None:
    try:
        return get_typesense_config()
    except Exception:
        return None


def ensure_collection(client: typesense.Client, crew: str = "v2-default") -> None:
    """Ensure the per-crew collection exists. Create if missing."""
    schema = make_schema(crew)
    try:
        client.collections[schema["name"]].retrieve()
    except ObjectNotFound:
        try:
            client.collections.create(schema)
            logger.info("Created collection %s", schema["name"])
        except ObjectAlreadyExists:
            pass


def recreate_collection(client: typesense.Client, crew: str = "v2-default") -> None:
    """Drop and recreate a crew's collection."""
    name = collection_name(crew)
    try:
        client.collections[name].delete()
        logger.info("Deleted collection %s", name)
    except ObjectNotFound:
        pass
    schema = make_schema(crew)
    client.collections.create(schema)
    logger.info("Created collection %s", name)
