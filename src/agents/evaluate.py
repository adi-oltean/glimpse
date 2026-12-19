"""Candidate evaluation using agent crews.

Gets work from StateDB. Runs agents on each candidate.
"""

import argparse
import logging
from datetime import datetime, timezone

import yaml

from src.config import CANDIDATES_DIR, load_job_configs
from src.candidate_paths import profile_path as _profile_path
from src.models.candidate import load_candidate_yaml, save_candidate_yaml
from src.agents.runner import get_resume_text, run_agent_on_candidate
from src.agent_crews import AgentCrew, load_agent_crew

logger = logging.getLogger(__name__)


def get_job_category_for_candidate(candidate, job_configs: list) -> str:
    job_id_to_category = {}
    for jc in job_configs:
        for jid in jc.greenhouse_job_ids:
            job_id_to_category[jid] = jc.category
    for app in candidate.applications:
        cat = job_id_to_category.get(app.job_id)
        if cat:
            return cat
    return "engineering"


def get_job_config_for_candidate(candidate, job_configs: list) -> dict | None:
    """Get the full job config dict for a candidate's application."""
    job_id_to_config = {}
    for jc in job_configs:
        for jid in jc.greenhouse_job_ids:
            job_id_to_config[jid] = jc
    for app in candidate.applications:
        jc = job_id_to_config.get(app.job_id)
        if jc:
            import hashlib
            from src.config import GLIMPSE_CONFIGS_DIR
            yaml_path = GLIMPSE_CONFIGS_DIR / "jobs" / f"{jc.name}.yaml"
            yaml_hash = ""
            if yaml_path.exists():
                yaml_hash = hashlib.md5(yaml_path.read_bytes()).hexdigest()[:8]
            return {
                "name": jc.name,
                "category": jc.category,
                "description": getattr(jc, "description", ""),
                "requirements": getattr(jc, "requirements", []),
                "preferred_experience": getattr(jc, "preferred_experience", []),
                "jd_path": getattr(jc, "jd_path", ""),
                "yaml_hash": yaml_hash,
            }
    return None


def save_eval_for_set(evaluation, agent_crew: AgentCrew) -> None:
    path = agent_crew.eval_path(evaluation.candidate_id, evaluation.agent_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        yaml.dump(evaluation.model_dump(mode="json"), f, default_flow_style=False, sort_keys=False)


def compute_composite_score(candidate_id: int, agent_crew: AgentCrew) -> tuple[float, str]:
    from src.eval_reader import load_evaluations

    ranking = agent_crew.ranking
    agent_weights = ranking.get("agent_weights", {})
    tier_config = ranking.get("tiers", {})

    weighted_sum = 0.0
    total_weight = 0.0
    evals = load_evaluations(candidate_id, crew=agent_crew.name)
    for eval_data in evals:
        agent_name = eval_data.get("agent_name", "")
        overall = eval_data.get("overall_score")
        if overall is not None:
            weight = agent_weights.get(agent_name, 0.1)
            weighted_sum += float(overall) * weight
            total_weight += weight

    if total_weight == 0:
        return 0.0, ""

    score = round(weighted_sum / total_weight, 2)
    tier = ""
    for tier_name in ["top", "above_average", "average", "below_average", "flagged"]:
        t = tier_config.get(tier_name, {})
        if score >= t.get("min_score", 0):
            tier = tier_name
            break

    return score, tier


def evaluate_candidate(candidate, agent_crew: AgentCrew, job_category: str):
    """Run needed agents on a candidate."""
    resume_text = get_resume_text(candidate)
    if not resume_text:
        return candidate

    needed = agent_crew.agents_needing_eval(candidate.id)
    if not needed:
        return candidate

    for agent_name in needed:
        agent_config = agent_crew.agents[agent_name]
        if agent_config.get("layer") != "L1":
            continue
        try:
            logger.info("  Running %s on %d (blind)", agent_name, candidate.id)
            evaluation, extracted = run_agent_on_candidate(
                agent_config, candidate, resume_text,
                job_category=job_category, blind=True,
            )
            save_eval_for_set(evaluation, agent_crew)
        except Exception as e:
            logger.error("  %s failed: %s", agent_name, e)

    # Composite score is per-crew — written by eval_composite to state.yaml, NOT profile.yaml
    return candidate


def run_evaluation_pipeline(
    agent_crew_name: str = "v2-default",
    limit: int | None = None,
    candidate_ids: list[int] | None = None,
) -> int:
    """Evaluate candidates. Gets work from StateDB."""
    from src.statedb_client import get_work, update
    from src.shutdown import should_stop, is_paused

    agent_crew = load_agent_crew(agent_crew_name)
    job_configs = load_job_configs()

    if candidate_ids:
        work_ids = candidate_ids
    else:
        work_ids = get_work("eval", limit=limit or 0, crew=agent_crew_name)

    if not work_ids:
        logger.info("Evaluation: nothing to do")
        return 0

    logger.info("Evaluating %d candidates with set '%s'", len(work_ids), agent_crew.name)
    evaluated = 0

    for cid in work_ids:
        if should_stop("evaluation"):
            logger.info("Graceful stop requested, exiting evaluation")
            break
        if is_paused("evaluation", cid):
            logger.info("Paused at candidate %d, exiting evaluation", cid)
            break

        pp = _profile_path(cid)
        if not pp.exists():
            continue
        candidate = load_candidate_yaml(pp)
        job_category = get_job_category_for_candidate(candidate, job_configs)

        needed = agent_crew.agents_needing_eval(cid)
        logger.info("[%d] %s %s — %d agents needed",
                    cid, candidate.first_name, candidate.last_name, len(needed))

        import time as _time
        _eval_start = _time.time()
        candidate = evaluate_candidate(candidate, agent_crew, job_category)
        _eval_ms = (_time.time() - _eval_start) * 1000
        evaluated += 1

        from src.stage_log import log_activity
        log_activity("evaluation", cid, duration_ms=_eval_ms)

        logger.info("  -> evaluated %d", cid)

    logger.info("Evaluation complete: %d candidates", evaluated)
    return evaluated


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", default="v2-default")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--ids", type=str)
    parser.add_argument("--model", type=str)
    args = parser.parse_args()

    if args.model:
        from src.llm import STEP_MODELS, OPUS, SONNET
        model_map = {"opus": OPUS, "sonnet": SONNET}
        STEP_MODELS["evaluation"] = model_map.get(args.model, args.model)

    candidate_ids = [int(x.strip()) for x in args.ids.split(",")] if args.ids else None
    run_evaluation_pipeline(agent_crew_name=args.set, limit=args.limit, candidate_ids=candidate_ids)
