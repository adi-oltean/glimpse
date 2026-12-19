"""Incremental Typesense indexer (per-crew collections).

Indexes candidates into crew-specific collections with plain field names.
Each crew gets its own Typesense collection: candidates_{crew_safe}.

Usage:
  .venv/bin/python -m src.search.incremental_index --crew v2-default
"""

import logging
import time

from src.config import CANDIDATES_DIR, DEMO_MODE, load_job_configs
from src.candidate_paths import CANDIDATES_BASE, profile_path, get_resume_text
from src.models.candidate import load_all_candidates
from src.search.typesense_client import get_typesense_client, ensure_collection, collection_name
from src.search.indexer import candidate_to_document, _build_job_category_map
from src.pipeline_state import load_state

logger = logging.getLogger(__name__)

BATCH_SIZE = 50
BATCH_DELAY = 1.0


def _add_crew_scores(doc: dict, state: dict, crew: str) -> None:
    """Add per-crew scores/tiers to document using plain field names."""
    for stage, field_prefix in [("eval", "eval"), ("screen", "screen"), ("pre-screen", "prescreen")]:
        stage_data = state.get(stage, {})
        crew_data = stage_data.get(crew, {})
        if not isinstance(crew_data, dict):
            continue
        if crew_data.get("score") is not None:
            doc[f"{field_prefix}_score"] = float(crew_data["score"])
        if crew_data.get("tier"):
            doc[f"{field_prefix}_tier"] = crew_data["tier"]

    # LLM judge 4-axis scores (plan 19): fit, smart, hardworking, trust.
    # These come from composite-llm-judge's provenance, not the cached
    # eval.{crew}.score (which only has the headline fit_score).
    judge = (
        (state.get("eval", {}).get(crew, {}) or {})
        .get("agents", {}).get("composite-llm-judge") or {}
    )
    judge_scores = judge.get("scores") or {}
    judge_confs = judge.get("confidences") or {}
    for axis in ("fit", "smart", "hardworking", "trust"):
        val = judge_scores.get(axis)
        if val is not None:
            try:
                doc[f"judge_{axis}"] = float(val)
            except (TypeError, ValueError):
                pass
        conf = judge_confs.get(axis)
        if conf is not None:
            try:
                doc[f"judge_{axis}_conf"] = float(conf)
            except (TypeError, ValueError):
                pass


def _rebuild_scatter_cache(client, coll_name: str, crew: str) -> None:
    """Read all docs from Typesense and write scatter/{crew}/cache.msgpack.

    Scatter data = candidate list with plain field names (no resume_text),
    plus eval dimension scores and ranking data.
    """
    import msgpack
    from pathlib import Path
    from src.config import GLIMPSE_DATA_DIR
    from src.ranking import load_candidate_scores
    from src.ranking_stage import rankings_cache_path

    # Read all candidates from this crew's Typesense collection
    scatter_fields = "id,full_name,applied_at,tags,application_statuses,job_categories,eval_score,screen_score,prescreen_score,eval_tier,screen_tier,prescreen_tier,judge_fit,judge_smart,judge_hardworking,judge_trust,judge_fit_conf,judge_smart_conf,judge_hardworking_conf,judge_trust_conf"
    candidates = []
    page = 1
    while True:
        result = client.collections[coll_name].documents.search({
            "q": "*", "per_page": 250, "page": page,
            "include_fields": scatter_fields,
        })
        for hit in result.get("hits", []):
            d = hit["document"]
            candidates.append({
                "id": int(d["id"]),
                "name": d.get("full_name", ""),
                "applied_at": d.get("applied_at", 0),
                "tags": d.get("tags", []),
                "app_statuses": d.get("application_statuses", []),
                "job_categories": d.get("job_categories", []),
                "eval_score": d.get("eval_score", 0),
                "screen_score": d.get("screen_score", 0),
                "prescreen_score": d.get("prescreen_score", 0),
                "eval_tier": d.get("eval_tier", ""),
                "screen_tier": d.get("screen_tier", ""),
                "prescreen_tier": d.get("prescreen_tier", ""),
                "judge_fit": d.get("judge_fit", 0),
                "judge_smart": d.get("judge_smart", 0),
                "judge_hardworking": d.get("judge_hardworking", 0),
                "judge_trust": d.get("judge_trust", 0),
                "judge_fit_conf": d.get("judge_fit_conf", 0),
                "judge_smart_conf": d.get("judge_smart_conf", 0),
                "judge_hardworking_conf": d.get("judge_hardworking_conf", 0),
                "judge_trust_conf": d.get("judge_trust_conf", 0),
            })
        if len(result.get("hits", [])) < 250:
            break
        page += 1

    if not candidates:
        return

    # Add eval dimension scores
    all_dims = set()
    for c in candidates:
        scores = load_candidate_scores(c["id"], crew=crew)
        if scores:
            dim_scores = {}
            for agent_name, dims in scores.items():
                for dim_name, score in dims.items():
                    dim_scores[f"{agent_name}:{dim_name}"] = score
                    all_dims.add(f"{agent_name}:{dim_name}")
            c["scores"] = dim_scores
        else:
            c["scores"] = {}
        # Plan 18 P9 cleanup: `has_eval` field removed from the scatter
        # cache. It was vestigial from the deleted has_eval() function
        # (plan 16). Frontend uses `len(scores) > 0` instead.

    # Add rankings
    rcache = rankings_cache_path(crew)
    if rcache.exists():
        try:
            with open(rcache, "rb") as f:
                rankings = msgpack.unpackb(f.read(), raw=False)
            rankings = {int(k): v for k, v in rankings.items()}
            for c in candidates:
                r = rankings.get(c["id"], {})
                c["wa_score"] = r.get("wa_score", 0)
                c["lx_survival"] = r.get("lx_survival", 0)
                c["pa_layer"] = r.get("pa_layer", 999)
        except Exception:
            pass

    # Application age is computed client-side from applied_at (always
    # accurate as time passes; no reindex needed).

    axes = scatter_axes(all_dims)

    # Write cache
    cache_dir = GLIMPSE_DATA_DIR / "scatter" / crew
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / "cache.msgpack"
    data = {"candidates": candidates, "axes": axes, "total": len(candidates)}
    with open(cache_file, "wb") as f:
        f.write(msgpack.packb(data, use_bin_type=True))

    logger.info("[%s] Scatter cache: %d candidates, %d axes", crew, len(candidates), len(axes))


def scatter_axes(all_dims):
    """Shared axis definitions for the live index and the browser demo."""
    axes = [
        {"key": "eval_score", "label": "Eval Score"},
        {"key": "judge_fit", "label": "Judge: Fit"},
        {"key": "judge_smart", "label": "Judge: Smart"},
        {"key": "judge_hardworking", "label": "Judge: Hardworking"},
        {"key": "judge_trust", "label": "Judge: Trust"},
        {"key": "screen_score", "label": "Screen Score"},
        {"key": "prescreen_score", "label": "Pre-screen Score"},
        {"key": "wa_score", "label": "Weighted Average"},
        {"key": "lx_survival", "label": "Lexicase Survival Rate"},
        {"key": "pa_layer", "label": "Pareto Layer (lower=better)"},
        {"key": "application_age", "label": "Application Age (days)"},
    ]
    for dim in sorted(all_dims):
        agent, dname = dim.split(":", 1)
        # Skip composite-llm-judge dims — already exposed as judge_* axes
        if agent == "composite-llm-judge":
            continue
        short_agent = agent.replace("advocate-", "").replace("screener-", "scr:")
        axes.append({"key": f"scores.{dim}", "label": f"{short_agent}:{dname}"})
    return axes


def run_incremental_index(crew: str = "v2-default", full_first: bool = True,
                          *, once: bool = False) -> None:
    """Continuously index candidates into a crew's Typesense collection."""
    from src.shutdown import should_stop, is_paused

    client = get_typesense_client(timeout=30)
    coll_name = collection_name(crew)
    ensure_collection(client, crew)

    job_configs = load_job_configs()
    job_category_map = _build_job_category_map(job_configs)

    pass_num = 0
    total_indexed = 0
    while not should_stop("indexing"):
        pass_num += 1
        indexed = 0
        skipped = 0
        errors = 0
        logger.info("[%s] Index pass #%d scanning...", crew, pass_num)

        # Get index_hash for all docs currently in this crew's collection
        ts_hashes = {}
        if not full_first or pass_num > 1:
            try:
                page = 1
                while True:
                    result = client.collections[coll_name].documents.search({
                        "q": "*",
                        "per_page": 250,
                        "page": page,
                        "include_fields": "id,index_hash",
                    })
                    for hit in result.get("hits", []):
                        doc = hit["document"]
                        ts_hashes[doc["id"]] = doc.get("index_hash", "")
                    if len(result.get("hits", [])) < 250:
                        break
                    page += 1
            except Exception as e:
                logger.warning("Failed to fetch hashes from %s: %s", coll_name, e)

        # Scan candidates
        candidates = load_all_candidates(CANDIDATES_DIR)
        batch = []
        state = None

        for c in candidates:
            if should_stop("indexing"):
                break
            if is_paused("indexing", c.id):
                break

            cid_str = str(c.id)
            pp = profile_path(c.id)
            if not pp.exists():
                continue

            # Compare index_hash
            state = load_state(c.id)
            if ts_hashes:
                current_hash = state.get("index_hash", "")
                existing_hash = ts_hashes.get(cid_str, "")
                if current_hash and current_hash == existing_hash:
                    skipped += 1
                    continue

            # Build document with plain crew-specific fields
            try:
                resume_text = get_resume_text(c.id)
                doc = candidate_to_document(c, job_category_map, resume_text)
                _add_crew_scores(doc, state, crew)
                batch.append(doc)
            except Exception as e:
                logger.warning("Failed to build doc for %d: %s", c.id, e)
                errors += 1
                continue

            # Flush batch
            if len(batch) >= BATCH_SIZE:
                _batch_start = time.time()
                try:
                    results = client.collections[coll_name].documents.import_(
                        batch, {"action": "upsert"}
                    )
                    ok = sum(1 for r in results if not (isinstance(r, dict) and r.get("success") is False))
                    indexed += ok
                    errors += len(batch) - ok
                    _batch_ms = (time.time() - _batch_start) * 1000
                    _per_doc_ms = _batch_ms / len(batch) if batch else 0
                    from src.stage_log import log_activity
                    for doc in batch[:ok]:
                        log_activity("indexing", int(doc["id"]), duration_ms=round(_per_doc_ms, 1))
                except Exception as e:
                    logger.warning("Batch import to %s failed: %s", coll_name, e)
                    errors += len(batch)
                batch = []
                logger.info("[%s] Indexed %d so far...", crew, indexed)
                # The one-shot demo owns its disposable Typesense server.
                if not (once and DEMO_MODE):
                    time.sleep(BATCH_DELAY)

        # Flush remaining
        if batch and not should_stop("indexing"):
            batch_start = time.monotonic()
            try:
                results = client.collections[coll_name].documents.import_(
                    batch, {"action": "upsert"}
                )
                ok = sum(1 for r in results if not (isinstance(r, dict) and r.get("success") is False))
                indexed += ok
                errors += len(batch) - ok
                from src.stage_log import log_activity
                elapsed_ms = (time.monotonic() - batch_start) * 1000 / len(batch)
                for doc, result in zip(batch, results):
                    success = not isinstance(result, dict) or result.get("success") is not False
                    log_activity("indexing", int(doc["id"]), ok=success, duration_ms=elapsed_ms)
            except Exception as e:
                logger.warning("Final batch to %s failed: %s", coll_name, e)
                errors += len(batch)

        total_indexed += indexed
        total_scanned = indexed + skipped + errors
        logger.info("[%s] Pass #%d: %d scanned, %d indexed, %d skipped, %d errors",
                    crew, pass_num, total_scanned, indexed, skipped, errors)

        # Rebuild scatter cache from Typesense collection (all plain field names)
        if indexed > 0 or pass_num == 1:
            try:
                _rebuild_scatter_cache(client, coll_name, crew)
            except Exception as e:
                if once:
                    raise
                logger.warning("[%s] Scatter cache rebuild failed: %s", crew, e)

        if once:
            if errors or indexed + skipped != len(candidates):
                raise RuntimeError(f"Indexing failed for {errors} records")
            return

        if should_stop("indexing"):
            break

        delay = 30 if indexed > 0 else 120
        logger.info("[%s] Sleeping %ds...", crew, delay)
        for _ in range(delay):
            if should_stop("indexing"):
                break
            time.sleep(1)

    logger.info("[%s] Indexer stopped", crew)


if __name__ == "__main__":
    import argparse
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser()
    parser.add_argument("--crew", default="v2-default")
    args = parser.parse_args()
    run_incremental_index(crew=args.crew)
