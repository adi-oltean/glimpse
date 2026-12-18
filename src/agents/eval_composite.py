"""DEPRECATED — composite is now an aggregator agent (plan 18 P9 / Q19 / R7).

The singleton `eval-composite` stage was removed by plan 18 P9 because
composites should not be a special case. They are now
`agent_type: aggregator` agents that run via the same `eval-{agent}`
stage as scoring and detector agents. The aggregation math lives in
`src/aggregators.py`.

This module remains as a stub:
- The `run_composite()` function is preserved for backward-compat with
  any external script that imports it directly. It logs a deprecation
  warning, then delegates to the same code path the eval worker now
  uses for aggregator-type agents.
- The CLI entry point (`python -m src.agents.eval_composite`) exits 0
  with a deprecation log. The pipeline no longer schedules this stage.

To replace this with an aggregator: add the agent to the relevant
crew yaml, e.g. `composite-weighted-mean` (already added to v2-default).
"""

import argparse
import logging

from src.candidate_paths import profile_path as _profile_path
from src.models.candidate import load_candidate_yaml, save_candidate_yaml
from src.agents.evaluate import compute_composite_score
from src.agent_crews import load_agent_crew

logger = logging.getLogger(__name__)


def run_composite(agent_crew_name: str = "v2-default") -> int:
    """Finalize candidates where all agents are done. Returns count finalized."""
    from src.statedb_client import get_work, update
    from src.shutdown import should_stop
    from src.stage_log import log_activity

    agent_crew = load_agent_crew(agent_crew_name)

    # Candidates needing eval (not yet ok for this crew)
    work_ids = get_work("eval", limit=0, crew=agent_crew.name)
    if not work_ids:
        return 0

    finalized = 0
    for cid in work_ids:
        if should_stop("eval-composite") or should_stop("evaluation"):
            break

        # Check if ALL eval agents have finished (not screening agents)
        from src.eval_reader import agents_needing_eval as _agents_needing
        eval_agent_names = agent_crew.eval_agent_names()
        needed = _agents_needing(cid, eval_agent_names,
                                 agent_crew.agent_hashes(), crew=agent_crew.name)
        if needed:
            continue  # still waiting for agent stages

        pp = _profile_path(cid)
        if not pp.exists():
            continue

        # Compute composite score
        import time as _time
        _comp_start = _time.time()
        score, tier = compute_composite_score(cid, agent_crew)
        if score == 0:
            continue

        # Copy screening scores into eval provenance for unified view
        from src.statedb_client import get_state
        cur_state = get_state(cid)
        screen_data = cur_state.get("screen", {})
        crew_screen = screen_data.get(agent_crew.name, {})
        screen_agents = crew_screen.get("agents", {})
        if screen_agents:
            eval_state = cur_state.get("eval", {})
            crew_eval = eval_state.get(agent_crew.name, {"agents": {}})
            if "agents" not in crew_eval:
                crew_eval["agents"] = {}
            for sa_name, sa_data in screen_agents.items():
                crew_eval["agents"][sa_name] = {**sa_data, "source": "screen"}
            update(cid, "eval", **{agent_crew.name: crew_eval})

        # Score is per-crew only — stored in state.yaml via StateDB, NOT profile.yaml
        # (profile.yaml composite_score/tier are banned global fields)

        # Mark eval done in StateDB (per-crew)
        _comp_ms = (_time.time() - _comp_start) * 1000
        from src.statedb_client import get_state
        cur = get_state(cid)
        crew_eval = cur.get("eval", {}).get(agent_crew.name, {})
        crew_eval["ok"] = True
        crew_eval["score"] = score
        crew_eval["tier"] = tier
        crew_eval["crew_hash"] = agent_crew.crew_hash()
        update(cid, "eval", **{agent_crew.name: crew_eval})
        log_activity("eval-composite", cid, duration_ms=_comp_ms)
        finalized += 1

        logger.info("[composite] %d: score=%.1f tier=%s", cid, score, tier)

    if finalized:
        logger.info("Composite: finalized %d candidates", finalized)
    return finalized


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.warning(
        "DEPRECATED: `python -m src.agents.eval_composite` is a no-op. "
        "Composite is now an aggregator agent (e.g. `composite-weighted-mean` in "
        "v2-default crew). Plan 18 P9 / Q19 / R7. See docs/specs/execution-model.md."
    )
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", default="v2-default")
    args = parser.parse_args()
    # Exit 0 — the new aggregator agents run via eval_agent.py
