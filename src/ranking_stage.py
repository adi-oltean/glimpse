"""Ranking pipeline stage.

Computes weighted_average, lexicase, and pareto rankings per crew from
evaluation scores. Writes results to .rankings_cache_{crew}.msgpack.

Usage:
  .venv/bin/python -m src.ranking_stage --crew v2-default
"""

import json
import logging
import time
from pathlib import Path

import msgpack

from src.config import GLIMPSE_DATA_DIR
from src.ranking import (
    load_candidate_scores,
    weighted_average_rank,
    lexicase_rank,
    pareto_rank,
)

logger = logging.getLogger(__name__)


def rankings_cache_path(crew: str) -> Path:
    """Per-crew rankings cache file."""
    d = GLIMPSE_DATA_DIR / "rankings" / crew
    d.mkdir(parents=True, exist_ok=True)
    return d / "cache.msgpack"


def run_rankings(crew: str = "v2-default") -> int:
    """Compute all rankings for a crew and write to cache. Returns candidate count."""
    from src.candidate_paths import CANDIDATES_BASE

    t0 = time.time()

    # Load scores for this crew
    candidate_scores = {}
    if CANDIDATES_BASE.exists():
        for cdir in CANDIDATES_BASE.iterdir():
            if not cdir.is_dir():
                continue
            try:
                cid = int(cdir.name)
                scores = load_candidate_scores(cid, crew=crew)
                if scores:
                    candidate_scores[cid] = scores
            except Exception:
                pass

    t_load = time.time() - t0
    logger.info("Rankings [%s]: loaded %d candidates in %.0fms", crew, len(candidate_scores), t_load * 1000)

    if not candidate_scores:
        return 0

    # Weighted average (fast, <1s)
    t1 = time.time()
    wa_results = weighted_average_rank(candidate_scores)
    t_wa = time.time() - t1
    logger.info("Rankings [%s]: weighted_average %.1fs", crew, t_wa)

    # Lexicase (moderate, ~10-30s)
    t2 = time.time()
    lx_results = lexicase_rank(candidate_scores)
    t_lx = time.time() - t2
    logger.info("Rankings [%s]: lexicase %.1fs", crew, t_lx)

    # Pareto
    t3 = time.time()
    pa_results = pareto_rank(candidate_scores)
    t_pa = time.time() - t3
    logger.info("Rankings [%s]: pareto %.1fs (%d candidates)", crew, t_pa, len(candidate_scores))

    # Build consolidated rankings dict
    wa_map = {r["candidate_id"]: r for r in wa_results}
    lx_map = {r["candidate_id"]: r for r in lx_results}
    pa_map = {r["candidate_id"]: r for r in pa_results}

    rankings = {}
    for cid in candidate_scores:
        r = {}
        if cid in wa_map:
            r["wa_score"] = wa_map[cid].get("score", 0)
        if cid in lx_map:
            r["lx_survival"] = lx_map[cid].get("survival_rate", 0)
        if cid in pa_map:
            r["pa_layer"] = pa_map[cid].get("pareto_layer", 999)
            r["pa_front"] = pa_map[cid].get("is_front", False)
        rankings[cid] = r

    # Write per-crew cache
    cache_path = rankings_cache_path(crew)
    with open(cache_path, "wb") as f:
        f.write(msgpack.packb({str(k): v for k, v in rankings.items()}, use_bin_type=True))

    total_time = time.time() - t0
    logger.info("Rankings [%s]: done in %.1fs (wa=%.1fs, lx=%.1fs, pa=%.1fs), %d candidates",
                crew, total_time, t_wa, t_lx, t_pa, len(rankings))

    from src.stage_log import log_activity
    recent_cid = max(rankings.keys()) if rankings else 0
    log_activity("ranking", recent_cid, duration_ms=round(total_time * 1000),
                 details=json.dumps({
                     "crew": crew,
                     "candidates": len(rankings),
                     "wa_s": round(t_wa, 1),
                     "lx_s": round(t_lx, 1),
                     "pa_s": round(t_pa, 1),
                 }))

    return len(rankings)


if __name__ == "__main__":
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--crew", default="v2-default")
    args = parser.parse_args()
    count = run_rankings(crew=args.crew)
    if count == 0:
        print("nothing to do")
