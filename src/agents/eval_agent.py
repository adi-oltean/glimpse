"""Per-agent evaluation worker.

Runs a single agent type across candidates. Multiple workers can run
the same agent — StateDB allocates non-overlapping batches.

Usage:
  .venv/bin/python -m src.agents.eval_agent --agent advocate-education
  .venv/bin/python -m src.agents.eval_agent --agent screener-fit --limit 10
"""

import argparse
import json
import logging
import signal
import time
from datetime import datetime, timezone
from pathlib import Path

from src.config import load_job_configs, LOGS_DIR
from src.candidate_paths import profile_path as _profile_path
from src.models.candidate import load_candidate_yaml
from src.agents.runner import get_resume_text, run_agent_on_candidate, build_agent_prompt
from src.statedb_client import StateDBEpochChanged
from src.agents.evaluate import save_eval_for_set, get_job_category_for_candidate, get_job_config_for_candidate
from src.agent_crews import load_agent_crew

logger = logging.getLogger(__name__)

INJECTION_LOG = LOGS_DIR / "prompt_injection.jsonl"
GH_BASE_URL = "https://app8.greenhouse.io/people"


def _log_injection(cid: int, flags: list[str]) -> None:
    """Persistently log prompt injection detections with GH URL."""
    INJECTION_LOG.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "candidate_id": cid,
        "greenhouse_url": f"{GH_BASE_URL}/{cid}",
        "patterns": flags,
    }
    try:
        with open(INJECTION_LOG, "a") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception:
        pass
    logger.warning("Prompt injection logged for %d: %s — %s/%d", cid, flags, GH_BASE_URL, cid)


def _check_deps_or_skip(state: dict, crew: str,
                        deps: list[str]) -> tuple[bool, list[str]]:
    """Plan 18 F4 / R4: refuse to run an agent if any declared parent
    has no valid provenance entry.

    Returns `(blocked, missing)` where:
    - `blocked` is True if at least one dep is missing → caller should
      deallocate and skip the candidate.
    - `missing` is the list of missing parent agent names (for logging).

    A parent is considered "valid" if it has either an `input_hash`
    (post-F1 provenance) or a `config_hash` (legacy pre-F1 provenance).
    The fallback to `config_hash` keeps aggregators working on legacy
    candidates without requiring a one-shot stamp script — see the
    matching backward-compat path in `AgentCrew.agent_input_hash`.

    Pure function: no I/O, no side effects. The eval worker calls this
    after F1's `agents_needing_eval` and BEFORE the LLM call.
    """
    if not deps:
        return False, []
    agents_state = (
        ((state or {}).get("eval", {}) or {})
        .get(crew, {})
        .get("agents", {})
        or {}
    )
    missing: list[str] = []
    for dep in deps:
        prov = agents_state.get(dep) or {}
        if not (prov.get("input_hash") or prov.get("config_hash")):
            missing.append(dep)
    return (bool(missing), missing)


def _candidate_health_check(state: dict, crew: str) -> tuple[bool, str, str]:
    """Plan 18 P9 follow-up — fail-fast at allocation time.

    Scans the entire eval block of the candidate for the current crew.
    If ANY agent provenance is broken (synth-shaped, ok=false, null
    overall, non-numeric overall, non-dict prov), the worker should
    skip this candidate entirely for any further eval-stage work
    until the broken agent is fixed.

    The principle: a candidate is either entirely valid (every agent
    produced good data) or entirely broken (some agent failed and we
    stop). No mixed states. Once broken, no further dependent agents
    run on it. The aggregator is never even attempted, so there are
    no `AggregatorRefused` log entries piling up.

    The verifier (data_integrity_verifier, P7 / F8) is the backstop
    that finds candidates that somehow slipped past this check due to
    a bug in the framework. In a healthy system the verifier finds
    zero broken-data candidates.

    Returns `(broken, agent_name, reason)`. If `broken` is True, the
    caller should deallocate and skip the candidate without running
    any LLM call. `agent_name` and `reason` are for logging only.

    Pure function: no I/O, no side effects. Reuses the same predicates
    as `aggregators._validate_parent` so all three layers (write-time
    strict validator, worker pre-check, aggregator validator) agree on
    what "broken" means.
    """
    from src.aggregators import _is_synth_shape

    agents_state = (
        ((state or {}).get("eval", {}) or {})
        .get(crew, {})
        .get("agents", {})
        or {}
    )
    if not agents_state:
        return (False, "", "")

    for name, prov in agents_state.items():
        if not isinstance(prov, dict):
            return (True, name, "provenance is not a dict")
        if not prov:
            # Empty dict is treated as "no provenance" (still recoverable),
            # not "broken". The dep gate will block downstream agents
            # if they need this parent. Skip rather than mark broken.
            continue
        if prov.get("ok") is False:
            return (True, name, f"ok=false (reason: {prov.get('failure_reason') or prov.get('reason') or 'unknown'})")
        if "detected" in prov:
            # Detector-type entry. Doesn't have overall_score by design.
            # The detector is "done" if `detected` is a boolean.
            if not isinstance(prov.get("detected"), bool):
                return (True, name, "detector entry has non-boolean `detected`")
            continue
        overall = prov.get("overall_score")
        if overall is None:
            # No score yet — still recoverable, not broken. The dep
            # gate handles "needs run" via agents_needing_eval; we
            # only flag candidates whose data is *actively* corrupt.
            continue
        try:
            overall_f = float(overall)
        except (TypeError, ValueError):
            return (True, name, f"overall_score is not numeric ({overall!r})")
        # Now run the same synth-shape detector the aggregator uses
        is_synth, reason = _is_synth_shape(prov.get("scores"), overall_f)
        if is_synth:
            return (True, name, f"synth-shaped data ({reason}, overall_score={overall_f})")

    return (False, "", "")


def run_agent_stage(
    agent_name: str,
    agent_crew_name: str = "v2-default",
    limit: int | None = None,
    worker_id: str = "",
    since: str = "",
) -> int:
    """Run one agent on allocated candidates. Returns count processed."""
    from src.statedb_client import allocate_work, deallocate_work, update
    from src.shutdown import should_stop
    from src.stage_log import log_activity

    stage_name = f"eval-{agent_name}"
    agent_crew = load_agent_crew(agent_crew_name)
    job_configs = load_job_configs()

    if agent_name not in agent_crew.agents:
        logger.error("Agent '%s' not in crew '%s'", agent_name, agent_crew_name)
        return 0

    # Skip screening agents — they run in screening stage, not eval
    if agent_name in agent_crew.screen_agent_names():
        logger.info("Agent '%s' is a screening agent, skipping in eval", agent_name)
        return 0

    agent_config = agent_crew.agents[agent_name]

    # Get allocated batch from StateDB (no overlap with other workers).
    # Pass the current crew_hash so StateDB ignores the cached
    # `eval.{crew}.ok` shortcut for any candidate whose stored crew_hash
    # is stale (e.g. after a new agent is added to the crew). Without
    # this, newly-introduced agents — including aggregators — would
    # never be discovered as work for already-finalized candidates.
    batch_size = limit or 5
    work_ids = allocate_work(
        stage_name, limit=batch_size, work_stage="eval",
        crew=agent_crew_name,
        expected_crew_hash=agent_crew.crew_hash(),
    )

    if not work_ids:
        return 0

    # Filter by application date if --since specified
    if since:
        from src.statedb_client import get_state
        filtered = []
        skipped = []
        for cid in work_ids:
            st = get_state(cid)
            apps = st.get("gh", {}).get("applications", [])
            applied = max((a.get("applied_at", "") for a in apps), default="")
            if applied >= since:
                filtered.append(cid)
            else:
                skipped.append(cid)
        if skipped:
            deallocate_work(stage_name, skipped)
            logger.info("[%s] %s: skipped %d candidates (before %s)", worker_id, agent_name, len(skipped), since)
        work_ids = filtered
        if not work_ids:
            return 0

    logger.info("[%s] %s: allocated %d candidates", worker_id, agent_name, len(work_ids))
    processed = 0
    remaining_ids = list(work_ids)

    # SIGTERM handler: deallocate remaining work immediately
    def _cleanup_handler(signum, frame):
        if remaining_ids:
            logger.info("[%s] SIGTERM: deallocating %d remaining", worker_id, len(remaining_ids))
            deallocate_work(stage_name, remaining_ids)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _cleanup_handler)

    try:
        for cid in work_ids:
            if should_stop(stage_name) or should_stop("evaluation"):
                logger.info("Stop requested for %s", stage_name)
                deallocate_work(stage_name, remaining_ids)
                remaining_ids.clear()
                break

            # Plan 18 P9 follow-up — fail-fast at allocation time.
            # Before doing ANYTHING for this candidate, check that its
            # existing eval provenance is healthy. If any agent on the
            # candidate is broken (synth-shaped, ok=false, non-numeric
            # overall, non-dict prov), the candidate is skipped for the
            # entire eval stage. No further dependent agents run on it.
            # The aggregator is never even attempted, so there's no
            # `AggregatorRefused` log noise from re-allocation cycles.
            # The verifier (data_integrity_verifier) is the backstop
            # that surfaces these candidates for operator recovery.
            from src.statedb_client import get_state as _get_state_for_health
            _live_state_for_health = _get_state_for_health(cid) or {}
            _broken, _broken_agent, _broken_reason = _candidate_health_check(
                _live_state_for_health, agent_crew.name
            )
            if _broken:
                logger.info(
                    "[%s] %s on %d: candidate skipped — broken-data on agent %r (%s)",
                    worker_id, agent_name, cid, _broken_agent, _broken_reason,
                )
                deallocate_work(stage_name, [cid])
                remaining_ids.remove(cid)
                continue

            # Skip if this agent already has a usable eval for this candidate.
            # Must use agents_needing_eval (not a stale "has provenance" check)
            # so that null-score and stale-config-hash entries get re-run.
            # See docs/plans/16-has-eval-null-score-bug.md.
            _needed_agents = agent_crew.agents_needing_eval(cid)
            if agent_name not in _needed_agents:
                # Plan 19 fix: stamp the current crew_hash when a
                # candidate is fully processed (agents_needing_eval is
                # empty for the entire crew). Without this, a
                # candidate that was processed before a new agent was
                # added to the crew stays "stale" from StateDB's
                # get_work perspective forever — because composite-
                # weighted-mean (the primary) already ran and won't
                # re-run, while composite-llm-judge has no reason to
                # write crew_hash (it's non-primary). The candidate
                # gets allocated → skipped → allocated → skipped in a
                # tight loop, burning worker cycles on already-done work.
                #
                # The invariant is "stored crew_hash == expected iff
                # the candidate is fully processed by the current crew
                # version". Any agent can re-establish the invariant
                # when it notices all work is done. This is cheap and
                # idempotent — subsequent ticks are no-ops.
                if not _needed_agents:
                    try:
                        from src.statedb_client import get_state as _gs, update as _upd
                        _cur = _gs(cid) or {}
                        _ev = (_cur.get("eval") or {}).get(agent_crew.name) or {}
                        _stored_hash = _ev.get("crew_hash", "")
                        _current_hash = agent_crew.crew_hash()
                        if _stored_hash != _current_hash:
                            _new_ev = dict(_ev)
                            _new_ev["crew_hash"] = _current_hash
                            _upd(cid, "eval", **{agent_crew.name: _new_ev})
                            logger.info(
                                "[%s] %s on %d: crew fully processed, "
                                "stamped crew_hash %s -> %s",
                                worker_id, agent_name, cid,
                                _stored_hash or "<none>", _current_hash,
                            )
                    except Exception as e:
                        logger.warning(
                            "[%s] failed to stamp crew_hash on %d: %s",
                            worker_id, cid, e,
                        )
                deallocate_work(stage_name, [cid])
                remaining_ids.remove(cid)
                continue

            # Plan 18 F4 / R4: refuse to run if any declared parent has
            # no valid input_hash provenance. The worker logs and skips;
            # the parent will be processed by its own eval-{parent}
            # stage worker first.
            agent_deps = (agent_config.get("deps") or [])
            if agent_deps:
                from src.statedb_client import get_state as _get_state_for_deps
                _state_for_deps = _get_state_for_deps(cid) or {}
                _blocked, _missing = _check_deps_or_skip(
                    _state_for_deps, agent_crew.name, agent_deps
                )
                if _blocked:
                    logger.info(
                        "[%s] %s on %d: blocked on missing parent provenance %s",
                        worker_id, agent_name, cid, _missing,
                    )
                    deallocate_work(stage_name, [cid])
                    remaining_ids.remove(cid)
                    continue

            pp = _profile_path(cid)
            if not pp.exists():
                deallocate_work(stage_name, [cid])
                remaining_ids.remove(cid)
                continue

            candidate = load_candidate_yaml(pp)
            resume_text = get_resume_text(candidate)
            if not resume_text:
                deallocate_work(stage_name, [cid])
                remaining_ids.remove(cid)
                continue

            # Plan 18 F2 short-circuit: if the per-run object file already
            # exists at the path matching the current input_hash, skip the
            # LLM call entirely. R7: done-ness = file exists.
            from src.statedb_client import get_state as _get_state_for_hash
            from src.eval_object_store import is_run_done as _is_run_done
            _live_state_pre = _get_state_for_hash(cid) or {}
            _expected_input_hash = agent_crew.agent_input_hash(agent_name, _live_state_pre)
            if _expected_input_hash and _is_run_done(
                cid, agent_crew.name, agent_name, _expected_input_hash
            ):
                logger.info(
                    "[%s] %s on %d: object file already exists for input_hash=%s, skipping",
                    worker_id, agent_name, cid, _expected_input_hash,
                )
                deallocate_work(stage_name, [cid])
                remaining_ids.remove(cid)
                continue

            job_category = get_job_category_for_candidate(candidate, job_configs)
            job_config = get_job_config_for_candidate(candidate, job_configs)

            start = time.time()
            try:
                # Plan 18 P9 (Q19/R7): aggregator agents do not call the
                # LLM. They consume parent provenance directly via
                # `src.aggregators.run_aggregator`. Same provenance,
                # same path, same lock — just a different compute step.
                if agent_config.get("type") == "aggregator":
                    from src.aggregators import run_aggregator
                    from src.models.candidate import Evaluation
                    # Read live state to gather parent provenance
                    _live_for_agg = _get_state_for_hash(cid) or {}
                    _crew_agents = (
                        ((_live_for_agg.get("eval", {}) or {})
                         .get(agent_crew.name, {}) or {})
                        .get("agents", {}) or {}
                    )
                    _parents = {
                        dep_name: _crew_agents.get(dep_name) or {}
                        for dep_name in (agent_config.get("deps") or [])
                    }
                    _agg_result = run_aggregator(agent_config, _parents)
                    evaluation = Evaluation(
                        candidate_id=cid,
                        agent_name=agent_name,
                        agent_type="aggregator",
                        layer=agent_config.get("layer", "L1"),
                        blind=True,
                        scores=_agg_result.get("scores") or {},
                        overall_score=_agg_result.get("overall_score"),
                        justifications={},
                        red_flags=[],
                        key_strengths=[],
                        brief=_agg_result.get("brief", ""),
                    )
                    extracted = {"tier": _agg_result.get("tier", "")}
                    # LLM judge follow-up: aggregators may now produce
                    # real cost + model (the judge calls an LLM; the
                    # weighted_average aggregator leaves `_cost` unset
                    # and we default to 0.0 + "aggregator"). The
                    # _cost/_model keys are internal-only and stripped
                    # from the eval file before it's persisted.
                    cost = float(_agg_result.get("_cost", 0.0) or 0.0)
                    model = _agg_result.get("_model") or "aggregator"
                    # Aggregator-produced enrichment fields (confidences,
                    # evidence) are carried through `extracted` so the
                    # agent_prov-assembly block below can merge them
                    # into the persisted provenance. Using `extracted`
                    # (the same channel the detector framework uses for
                    # `detected` / `reason`) avoids a new parameter.
                    _agg_confidences = _agg_result.get("confidences") or {}
                    _agg_evidence = _agg_result.get("evidence") or []
                    if _agg_confidences:
                        extracted["confidences"] = _agg_confidences
                    if _agg_evidence:
                        extracted["evidence"] = _agg_evidence
                    # Plan 19 phase 2 hotfix: if the judge response was
                    # missing confidence fields and the parser had to
                    # default them to 0.5, record which ones were
                    # defaulted so the UI can mark them distinctly.
                    _agg_defaulted = _agg_result.get("_defaulted_confidences") or []
                    if _agg_defaulted:
                        extracted["defaulted_confidences"] = _agg_defaulted
                else:
                    evaluation, extracted = run_agent_on_candidate(
                        agent_config, candidate, resume_text,
                        job_category=job_category, job_config=job_config,
                        blind=True, model=agent_crew.model_for_agent(agent_name) or None,
                    )
                    from src.llm import call as _llm_call
                    cost = getattr(_llm_call, 'last_cost', 0) or 0
                    model = getattr(_llm_call, 'last_model', 'unknown') or 'unknown'
                save_eval_for_set(evaluation, agent_crew)
                duration_ms = (time.time() - start) * 1000

                # Detector framework: if this agent is a detector and produced
                # a `detected` boolean, propagate the configured tag to
                # candidate.tags (idempotent). Mirrors how enrich.py writes
                # the "intern" tag. See docs/plans/17-detector-framework.md.
                # Plan 18 F6: profile.yaml read-modify-write under
                # exclusive lock so concurrent writers (enrich + this
                # detector tag write) don't clobber each other.
                detected = None
                if agent_config.get("type") == "detector":
                    detected = extracted.get("detected")
                    tag = agent_config.get("tag", "")
                    if detected and tag:
                        from src.candidate_paths import with_profile_lock
                        from src.models.candidate import (
                            load_candidate_yaml as _reload,
                            save_candidate_yaml,
                        )
                        with with_profile_lock(cid):
                            # Re-read under the lock to see any concurrent
                            # changes (e.g., a tag set by enrich)
                            fresh = _reload(pp)
                            if tag not in fresh.tags:
                                fresh.tags.append(tag)
                                save_candidate_yaml(fresh, pp)
                                logger.info(
                                    "[%s] %s tagged %d with %r",
                                    worker_id, agent_name, cid, tag,
                                )
                                # Reflect on the in-memory `candidate`
                                # so any subsequent code in this loop
                                # iteration sees the new tag.
                                if tag not in candidate.tags:
                                    candidate.tags.append(tag)

                # Store provenance in StateDB
                eval_path = agent_crew.eval_path(cid, agent_name)
                rel_path = str(eval_path.relative_to(eval_path.parents[2]))  # relative to candidate dir
                # Plan 18 F1: compute transitive input_hash and store it.
                # Read the live state once so the hash includes the
                # current parent input_hashes (if any) and the resume
                # content hashes (txt/md).
                _live_state = _get_state_for_hash(cid) or {}
                _input_hash = agent_crew.agent_input_hash(agent_name, _live_state)

                # Plan 18 F2: also write the per-run object file at the
                # content-addressed path. This is the source of truth;
                # state.yaml is a derived index. The lock + existence
                # check inside `write_run_if_new` makes the write
                # idempotent and race-free across concurrent workers
                # (R7, R8). If `_input_hash` is None (parent missing) we
                # skip the write — F4 will handle the dep gating.
                if _input_hash:
                    import yaml as _yaml_dump
                    from src.eval_object_store import write_run_if_new
                    _run_payload = _yaml_dump.dump(
                        evaluation.model_dump(mode="json"),
                        default_flow_style=False,
                        sort_keys=False,
                    )
                    _wrote = write_run_if_new(
                        cid, agent_crew.name, agent_name,
                        _input_hash, _run_payload,
                    )
                    if not _wrote:
                        logger.info(
                            "[%s] %s on %d: object file already existed for input_hash=%s "
                            "(concurrent writer), our output discarded",
                            worker_id, agent_name, cid, _input_hash,
                        )
                agent_prov = {
                    "config_hash": agent_crew.agent_hashes().get(agent_name, ""),
                    "input_hash": _input_hash,  # plan 18 F1
                    "config_path": f"glimpse-config/agents/{agent_name}.yaml",
                    "output_path": rel_path,
                    "model": model,
                    "blind": True,
                    "job": job_config.get("name", job_category) if job_config else job_category,
                    "job_config_path": f"glimpse-config/jobs/{job_config['name']}.yaml" if job_config else "",
                    "jd_hash": getattr(build_agent_prompt, '_last_jd_hash', ''),
                    "job_yaml_hash": job_config.get("yaml_hash", "") if job_config else "",
                    "at": datetime.now(timezone.utc).isoformat(),
                    "overall_score": float(evaluation.overall_score) if evaluation.overall_score is not None else None,
                    "scores": {k: float(v) for k, v in (evaluation.scores or {}).items()},
                    "justifications": evaluation.justifications or {},
                    "brief": evaluation.brief or "",
                    "key_strengths": evaluation.key_strengths or [],
                    "red_flags": evaluation.red_flags or [],
                }
                if detected is not None:
                    # Detector marker — agents_needing_eval reads this to
                    # decide "done" instead of overall_score.
                    agent_prov["detected"] = bool(detected)
                    if "confidence" in extracted:
                        agent_prov["confidence"] = extracted.get("confidence", "")
                    if "reason" in extracted:
                        agent_prov["reason"] = extracted.get("reason", "")
                # LLM judge enrichment (plan 19): 4-axis confidences,
                # evidence citations, and explicit version tag. These
                # fields are additive — readers that don't know about
                # them (the existing weighted_average path, the API
                # endpoint before plan 19 phase 5) ignore them.
                if agent_config.get("type") == "aggregator":
                    _conf = extracted.get("confidences") or {}
                    _ev = extracted.get("evidence") or []
                    if _conf:
                        agent_prov["confidences"] = _conf
                    if _ev:
                        agent_prov["evidence"] = _ev
                    _version = agent_config.get("version", "")
                    if _version:
                        agent_prov["judge_version"] = str(_version)
                    _defaulted = extracted.get("defaulted_confidences") or []
                    if _defaulted:
                        agent_prov["defaulted_confidences"] = _defaulted
                # Update eval.{crew}.agents.{agent} in state
                from src.statedb_client import get_state
                cur_state = get_state(cid)
                eval_state = cur_state.get("eval", {})
                crew_state = eval_state.get(agent_crew.name, {"agents": {}})
                if "agents" not in crew_state:
                    crew_state["agents"] = {}
                crew_state["agents"][agent_name] = agent_prov
                # Plan 18 P9 (Q19): if this is the crew's primary
                # aggregator, mirror its score+tier+ok+crew_hash into
                # the cached eval.{crew}.* fields for backward
                # compatibility with API/UI readers.
                #
                # Plan 18 P9 follow-up: ONLY the primary aggregator
                # writes `crew_hash`. Non-aggregator agents must leave
                # it untouched, otherwise they'd stamp the current
                # crew_hash on a candidate whose stale `ok=True` (from
                # the legacy composite stage) hasn't been cleared yet,
                # making the next `get_work(expected_crew_hash=...)`
                # incorrectly skip the candidate. The pair (`ok=True`,
                # `crew_hash=current`) is the unforgeable claim "this
                # candidate is fully evaluated by the current crew" —
                # only the aggregator is allowed to make that claim.
                if (agent_config.get("type") == "aggregator"
                        and agent_name == agent_crew.primary_aggregator
                        and evaluation.overall_score is not None):
                    crew_state["score"] = float(evaluation.overall_score)
                    crew_state["tier"] = extracted.get("tier", "")
                    crew_state["ok"] = True
                    crew_state["crew_hash"] = agent_crew.crew_hash()
                update(cid, "eval", **{agent_crew.name: crew_state})

                # Check for prompt injection flags from resume sanitization
                from src.agents.runner import _sanitize_resume_text
                injection_flags = getattr(_sanitize_resume_text, '_last_flags', [])
                if injection_flags:
                    _log_injection(cid, injection_flags)

                log_activity(stage_name, cid, duration_ms=duration_ms, cost=cost, model=model)
                processed += 1
                logger.info("[%s] %s on %d: %.1fs", worker_id, agent_name, cid, duration_ms / 1000)
            except StateDBEpochChanged:
                logger.warning("[%s] StateDB epoch changed, shutting down", worker_id)
                remaining_ids.clear()  # finally block will skip dealloc
                raise
            except Exception as e:
                duration_ms = (time.time() - start) * 1000
                from src.agents.runner import ModelRefusedError
                # Plan 21: terminal refusal (Opus AND Sonnet both refused).
                # Persist permanent `reason: model_refused` — never retry.
                if isinstance(e, ModelRefusedError):
                    logger.warning("[%s] %s refused for %d (refused_by=%s)",
                                   worker_id, agent_name, cid, e.refused_by)
                    log_activity(stage_name, cid, ok=False, error="model_refused",
                                 duration_ms=duration_ms)
                    try:
                        # NOTE: datetime/timezone are module-level imports
                        # at line 16; re-importing here would make
                        # `datetime` a function-local and UnboundLocalError
                        # the success path that uses it.
                        from src.statedb_client import get_state as _get_eval_state
                        _cur = (_get_eval_state(cid) or {}).get("eval") or {}
                        _crew_prev = dict(_cur.get(agent_crew_name) or {})
                        _crew_prev["ok"] = False
                        _crew_prev["reason"] = "model_refused"
                        _crew_prev["refused_by"] = list(e.refused_by)
                        _crew_prev["refused_agent"] = e.agent or agent_name
                        _crew_prev["at"] = datetime.now(timezone.utc).isoformat()
                        for k in ("fail_count", "last_fail_at", "last_error"):
                            _crew_prev.pop(k, None)
                        update(cid, "eval", **{agent_crew_name: _crew_prev})
                    except Exception as _persist_e:
                        logger.warning("[%s] Could not persist eval refusal for %d: %s",
                                       worker_id, cid, _persist_e)
                    deallocate_work(stage_name, [cid])
                    remaining_ids.remove(cid)
                    continue

                log_activity(stage_name, cid, ok=False, error=str(e), duration_ms=duration_ms)
                logger.error("[%s] %s on %d failed: %s", worker_id, agent_name, cid, e)

                # Persist failure with fail_count + last_fail_at so the
                # crew-aware get_work() applies exponential backoff. Without
                # this, the worker re-queues the same candidate forever and
                # burns thousands of dollars in repeated Opus calls.
                try:
                    from src.statedb_client import get_state as _get_eval_state
                    _cur = (_get_eval_state(cid) or {}).get("eval") or {}
                    _crew_prev = dict(_cur.get(agent_crew_name) or {})
                    _crew_prev["ok"] = False
                    _crew_prev["fail_count"] = (_crew_prev.get("fail_count") or 0) + 1
                    _crew_prev["last_fail_at"] = time.time()
                    _crew_prev["last_error"] = f"{agent_name}: {str(e)[:180]}"
                    update(cid, "eval", **{agent_crew_name: _crew_prev})
                except Exception as _persist_e:
                    logger.warning("[%s] Could not persist eval failure for %d: %s",
                                   worker_id, cid, _persist_e)

                # Stop the batch on fatal API errors (don't burn remaining candidates)
                import anthropic as _anthropic
                if isinstance(e, (_anthropic.RateLimitError, _anthropic.AuthenticationError)):
                    logger.warning("[%s] Fatal API error, stopping batch", worker_id)
                    deallocate_work(stage_name, [cid])
                    remaining_ids.remove(cid)
                    deallocate_work(stage_name, remaining_ids)
                    remaining_ids.clear()
                    break

            deallocate_work(stage_name, [cid])
            remaining_ids.remove(cid)
    finally:
        # Best-effort cleanup on any unexpected exit
        if remaining_ids:
            logger.warning("[%s] Cleanup: deallocating %d remaining", worker_id, len(remaining_ids))
            try:
                deallocate_work(stage_name, remaining_ids)
            except Exception:
                pass  # TTL expiry will catch it

    logger.info("[%s] %s: processed %d/%d", worker_id, agent_name, processed, len(work_ids))
    return processed


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", required=True, help="Agent name (e.g. advocate-education)")
    parser.add_argument("--set", default="v2-default", help="Agent crew name")
    parser.add_argument("--limit", type=int, default=None, help="Max candidates per batch")
    parser.add_argument("--worker-id", default="w0", help="Worker identifier for logging")
    parser.add_argument("--since", default="", help="Only process candidates applied since YYYY-MM-DD")
    args = parser.parse_args()
    run_agent_stage(args.agent, agent_crew_name=args.set, limit=args.limit,
                    worker_id=args.worker_id, since=args.since)
