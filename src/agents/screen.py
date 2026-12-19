"""Screening: run screening agents on candidates.

Gets work from StateDB. Runs screening agents from crew config (blind).
Stores per-agent provenance in StateDB.

Runs as either pre-screening (cheap Sonnet) or full screening (Opus)
depending on --phase flag. Pipeline runs both as separate stages.
"""

import argparse
import logging
from datetime import datetime, timezone

import yaml

from src.config import load_job_configs
from src.candidate_paths import screening_path as _screening_path, profile_path
from src.models.candidate import load_candidate_yaml
from src.agents.runner import (
    get_resume_text, build_candidate_profile, build_agent_prompt,
    run_claude_code, parse_agent_response,
)
from src.agents.evaluate import get_job_category_for_candidate, get_job_config_for_candidate
from src.agent_crews import load_agent_crew

logger = logging.getLogger(__name__)

REJECT_TIERS = {"below_average", "flagged"}


def screen_candidate(candidate, agent_crew, job_category: str,
                     job_config: dict | None = None,
                     model: str = "", phase: str = "screen") -> dict:
    """Run screening agents on a candidate.

    Args:
        model: override model (default: crew's model for each agent)
        phase: phase name stored in provenance (e.g. "pre-screen", "screen")

    Returns {tier, score, agents: {name: {overall_score, scores, model, ...}}}.
    """
    resume_text = get_resume_text(candidate)
    if not resume_text:
        return {"tier": "flagged", "score": 0, "reason": "no_resume", "agents": {}}

    screen_agents = agent_crew.screen_agent_names()
    if not screen_agents:
        return {"tier": "average", "score": 5.0, "agents": {}}

    profile_text = build_candidate_profile(candidate, resume_text, blind=True)

    prompts = []
    agent_names = []
    agent_configs = []
    SONNET = "claude-sonnet-4-20250514"
    for agent_name in screen_agents:
        if agent_name not in agent_crew.agents:
            continue
        config = agent_crew.agents[agent_name]
        prompt = build_agent_prompt(config, profile_text, job_category, job_config=job_config)
        agent_model = model or agent_crew.model_for_agent(agent_name) or SONNET
        # Plan 21: Opus refuses some candidates (stop_reason=refusal).
        # Fall back to Sonnet once. If Sonnet also refuses, the call
        # returns refused_by=[primary, fallback] and we persist
        # `model_refused` permanently in the per-crew state.
        item = {
            "prompt": prompt,
            "model": agent_model,
            "step": "screening",
            "candidate_id": str(candidate.id),
        }
        if agent_model != SONNET:
            item["fallback_model"] = SONNET
        prompts.append(item)
        agent_names.append(agent_name)
        agent_configs.append(config)

    from src.llm import call_parallel
    responses = call_parallel(prompts, max_workers=len(prompts))

    agent_results = {}
    overall_scores = []
    for agent_name, config, response in zip(agent_names, agent_configs, responses):
        # response is now a dict: {text, model_used, refused_by}
        text = response.get("text", "")
        refused_by = response.get("refused_by") or []
        model_used = response.get("model_used") or ""

        if not text and refused_by:
            # Plan 21: every attempted model refused. This is permanent
            # for identical content — don't retry.
            from src.agents.runner import ModelRefusedError
            raise ModelRefusedError(candidate.id, refused_by, agent=agent_name)
        if not text:
            # PLAN 18 F-extra (S6): empty response that's NOT a refusal
            # (e.g. transient API issue). Use generic failure → backoff.
            from src.agents.runner import AgentOutputValidationError
            raise AgentOutputValidationError(
                f"Empty model response for screen agent {agent_name!r} on "
                f"candidate {candidate.id}"
            )
        # parse_agent_response now raises on bad output (S4, S1-S3).
        # Let the exception propagate to the caller — no try/except here.
        evaluation, _ = parse_agent_response(text, config, candidate.id, blind=True)
        agent_model = model_used or model or agent_crew.model_for_agent(agent_name) or SONNET
        # PLAN 18 F-extra (S7): no more `if evaluation.overall_score else 5.0`.
        # A legitimate 0.0 must NOT be replaced with 5.0; a None overall_score
        # for a scoring agent is a real bug surfaced by parse_agent_response.
        if evaluation.overall_score is None:
            from src.agents.runner import AgentOutputValidationError
            raise AgentOutputValidationError(
                f"Screen agent {agent_name!r} returned no overall_score for "
                f"candidate {candidate.id}"
            )
        agent_results[agent_name] = {
            "overall_score": float(evaluation.overall_score),
            "scores": {k: float(v) for k, v in (evaluation.scores or {}).items()},
            "justifications": evaluation.justifications or {},
            "brief": evaluation.brief or "",
            "key_strengths": evaluation.key_strengths or [],
            "red_flags": evaluation.red_flags or [],
            "model": agent_model,
            "phase": phase,
            "config_hash": agent_crew.agent_hashes().get(agent_name, ""),
            "job": job_config.get("name", job_category) if job_config else job_category,
            "job_config_path": f"glimpse-config/jobs/{job_config['name']}.yaml" if job_config else "",
            "jd_hash": getattr(build_agent_prompt, '_last_jd_hash', ''),
            "job_yaml_hash": job_config.get("yaml_hash", "") if job_config else "",
            "at": datetime.now(timezone.utc).isoformat(),
        }
        overall_scores.append(agent_results[agent_name]["overall_score"])

    combine = agent_crew.screen_combine()
    if combine == "threshold":
        composite = min(overall_scores) if overall_scores else 0
    else:
        composite = sum(overall_scores) / len(overall_scores) if overall_scores else 0

    if composite >= 8.0: tier = "top"
    elif composite >= 6.5: tier = "above_average"
    elif composite >= 5.0: tier = "average"
    elif composite >= 2.5: tier = "below_average"
    else: tier = "flagged"

    return {"tier": tier, "score": round(composite, 2), "agents": agent_results}


def run_screening(agent_crew_name: str = "v2-default", limit: int | None = None,
                  phase: str = "screen", model: str = "") -> dict:
    """Screen candidates. Gets work from StateDB.

    Args:
        phase: which screening phase ("pre-screen" or "screen")
        model: override model for this phase
    """
    from src.statedb_client import get_work, update
    from src.shutdown import should_stop, is_paused

    agent_crew = load_agent_crew(agent_crew_name)
    job_configs = load_job_configs()

    stage = "pre-screen" if phase == "pre-screen" else "screen"
    work_ids = get_work(stage, limit=limit or 0, crew=agent_crew_name)
    if not work_ids:
        logger.info("Screening (%s): nothing to do", phase)
        return {"screened": 0}

    logger.info("Screening (%s): %d candidates to process", phase, len(work_ids))
    screened = 0

    for cid in work_ids:
        if should_stop("screening"):
            logger.info("Graceful stop requested")
            break
        if is_paused("screening", cid):
            break

        pp = profile_path(cid)
        if not pp.exists():
            continue
        candidate = load_candidate_yaml(pp)

        job_category = get_job_category_for_candidate(candidate, job_configs)
        job_config = get_job_config_for_candidate(candidate, job_configs)

        import time as _time
        _start = _time.time()
        try:
            result = screen_candidate(candidate, agent_crew, job_category,
                                      job_config=job_config, model=model, phase=phase)
            _ms = (_time.time() - _start) * 1000

            from src.llm import call as _llm_call
            _cost = getattr(_llm_call, 'last_cost', 0) or 0

            prov = {
                "ok": True,
                "crew_hash": agent_crew.crew_hash(),
                "tier": result["tier"],
                "score": result["score"],
                "phase": phase,
                "at": datetime.now(timezone.utc).isoformat(),
                "agents": result.get("agents", {}),
            }
            update(cid, stage, **{agent_crew.name: prov})

            # Fix #17: mirror screen agents into eval.{crew}.agents
            # so aggregator dep gates (e.g. composite-llm-judge which
            # depends on screener-fit) can find them. This mirror used
            # to live in eval_composite.py:75-82, which plan 18 P9
            # disabled. The mirror belongs with the producer (screen
            # worker) so it's written atomically with the screen data.
            # Only mirrors on the full screen phase (not pre-screen)
            # because aggregators depend on post-screen data.
            if stage == "screen" and result.get("agents"):
                from src.statedb_client import get_state as _get_state_for_mirror
                _cur = _get_state_for_mirror(cid) or {}
                _eval_state = _cur.get("eval") or {}
                _crew_eval = dict(_eval_state.get(agent_crew.name) or {})
                _eval_agents = dict(_crew_eval.get("agents") or {})
                for _sa_name, _sa_data in result["agents"].items():
                    _eval_agents[_sa_name] = {**_sa_data, "source": "screen"}
                _crew_eval["agents"] = _eval_agents
                update(cid, "eval", **{agent_crew.name: _crew_eval})

            screened += 1
            from src.stage_log import log_activity
            log_activity(stage, cid, duration_ms=_ms, cost=_cost, model=model or "sonnet")
        except Exception as e:
            _ms = (_time.time() - _start) * 1000
            from src.agents.runner import ModelRefusedError
            from src.stage_log import log_activity
            # Plan 21: terminal refusal (Opus AND Sonnet both refused).
            # Persist permanent `reason: model_refused` so get_work()
            # never queues this candidate for this crew again. No
            # fail_count / backoff — there is nothing to retry.
            if isinstance(e, ModelRefusedError):
                logger.warning("Screen refused for %d (refused_by=%s)", cid, e.refused_by)
                log_activity(stage, cid, ok=False, error="model_refused", duration_ms=_ms)
                try:
                    from src.statedb_client import get_state as _get_crew_state
                    _cur = (_get_crew_state(cid) or {}).get(stage) or {}
                    _crew_prev = dict(_cur.get(agent_crew.name) or {})
                    _crew_prev["ok"] = False
                    _crew_prev["reason"] = "model_refused"
                    _crew_prev["refused_by"] = list(e.refused_by)
                    _crew_prev["refused_agent"] = e.agent
                    _crew_prev["at"] = datetime.now(timezone.utc).isoformat()
                    # Drop any retry/backoff bookkeeping — this is permanent.
                    for k in ("fail_count", "last_fail_at", "last_error"):
                        _crew_prev.pop(k, None)
                    update(cid, stage, **{agent_crew.name: _crew_prev})
                except Exception as _persist_e:
                    logger.warning("Could not persist screen refusal for %d: %s", cid, _persist_e)
                continue

            logger.error("Screening failed for %d: %s", cid, e)
            log_activity(stage, cid, ok=False, error=str(e)[:100], duration_ms=_ms)
            # Persist failure with fail_count + last_fail_at so the
            # crew-aware get_work() applies exponential backoff. Without
            # this, the worker re-queues the same candidate forever and
            # burns thousands of dollars in repeated Opus calls on
            # candidates whose model response is empty / malformed.
            try:
                from src.statedb_client import get_state as _get_crew_state
                _cur = (_get_crew_state(cid) or {}).get(stage) or {}
                _crew_prev = dict(_cur.get(agent_crew.name) or {})
                _crew_prev["ok"] = False
                _crew_prev["fail_count"] = (_crew_prev.get("fail_count") or 0) + 1
                _crew_prev["last_fail_at"] = _time.time()
                _crew_prev["last_error"] = str(e)[:200]
                update(cid, stage, **{agent_crew.name: _crew_prev})
            except Exception as _persist_e:
                logger.warning("Could not persist screen failure for %d: %s", cid, _persist_e)
            import anthropic as _anthropic
            if isinstance(e, (_anthropic.RateLimitError, _anthropic.AuthenticationError)):
                logger.warning("Fatal API error, stopping screening")
                break

    logger.info("Screening (%s): %d screened", phase, screened)
    return {"screened": screened}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", default="v2-default")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--phase", default="screen", help="pre-screen or screen")
    parser.add_argument("--model", default="", help="Override model for this phase")
    args = parser.parse_args()
    run_screening(agent_crew_name=args.set, limit=args.limit,
                  phase=args.phase, model=args.model)
