"""Centralized eval file reader.

Single place for reading evaluation data. Reads output paths from
StateDB state (no filesystem globbing). Falls back to legacy YAML
scan for candidates without provenance in state.yaml.

Usage:
    from src.eval_reader import load_evaluations, load_scores
    evals = load_evaluations(candidate_id, crew="v2-default")
    scores = load_scores(candidate_id, crew="v2-default")
"""

import json
import logging
from pathlib import Path

from src.config import GLIMPSE_DATA_DIR
from src.yaml_io import load_yaml

logger = logging.getLogger(__name__)

CANDIDATES_DIR = GLIMPSE_DATA_DIR / "candidates"
DEFAULT_CREW = "v2-default"


def _candidate_dir(cid: int) -> Path:
    return CANDIDATES_DIR / str(cid)


def load_evaluations(candidate_id: int, crew: str = DEFAULT_CREW,
                     state: dict | None = None) -> list[dict]:
    """Load full evaluation data for a candidate.

    Returns list of eval dicts (scores, justifications, red flags, etc.).
    Reads from output_path in state.yaml provenance — no filename parsing.
    """
    cdir = _candidate_dir(candidate_id)
    if state is None:
        state_file = cdir / "state.yaml"
        if state_file.exists():
            with open(state_file) as f:
                state = load_yaml(f) or {}
        else:
            return []

    # Read from provenance (new path)
    eval_data = state.get("eval", {})
    crew_data = eval_data.get(crew, {})
    agents = crew_data.get("agents", {})

    evaluations = []
    for agent_name, prov in agents.items():
        output_path = prov.get("output_path", "")
        if not output_path:
            continue
        full_path = cdir / output_path
        if not full_path.exists():
            continue
        try:
            with open(full_path) as f:
                data = load_yaml(f)
            if data:
                evaluations.append(data)
        except Exception as e:
            logger.warning("Failed to load eval %s: %s", full_path, e)
    return evaluations
    # Plan 18 P9 cleanup: _legacy_load_evaluations filesystem-scan
    # fallback removed. Provenance is reliable since plan 13; the
    # legacy scan was a safety net we no longer need.


def load_scores(candidate_id: int, crew: str = DEFAULT_CREW,
                state: dict | None = None) -> dict[str, dict[str, float]]:
    """Load dimension scores for a candidate.

    Returns {agent_name: {dimension: score, ...}}.
    Reads from provenance in state.yaml (serialized by StateDB, no race).
    Falls back to YAML parsing for legacy candidates without scores in provenance.
    """
    cdir = _candidate_dir(candidate_id)
    if state is None:
        state_file = cdir / "state.yaml"
        if state_file.exists():
            with open(state_file) as f:
                state = load_yaml(f) or {}
        else:
            return {}

    eval_data = state.get("eval", {})
    crew_data = eval_data.get(crew, {})
    agents = crew_data.get("agents", {})

    # Read scores from provenance (new path — serialized via StateDB)
    scores = {}
    has_provenance_scores = False
    for agent_name, prov in agents.items():
        agent_scores = prov.get("scores")
        if agent_scores:
            scores[agent_name] = {k: float(v) for k, v in agent_scores.items()}
            has_provenance_scores = True

    return scores
    # Plan 18 P9 cleanup: legacy fallback to load_evaluations() removed.
    # Provenance is reliable since plan 13; if no scores are in the
    # provenance dict, the agent hasn't run, period.


def agents_needing_eval(candidate_id: int, agent_names: list[str],
                        current_hashes: dict[str, str],
                        crew: str = DEFAULT_CREW,
                        state: dict | None = None,
                        crew_obj=None) -> list[str]:
    """Return agents that need (re)evaluation.

    An agent needs eval if:
    - Not in state provenance (never run)
    - Provenance exists but has neither a numeric overall_score nor a
      `detected` field (v1 legacy / failed run)
    - **Plan 18 F1**: if `crew_obj` is given, the agent's stored
      `input_hash` is compared to the currently-computed transitive
      `input_hash` from `crew_obj.agent_input_hash`. Mismatch → stale.
    - Backward compat: if `crew_obj` is None OR the provenance has no
      `input_hash` field, fall back to comparing `config_hash` to
      `current_hashes` (the pre-F1 behavior). This means existing data
      keeps working without requiring the one-shot stamp script.

    The check is agent-type-agnostic: scoring agents store overall_score,
    detector agents store detected (bool). Either signal counts as "done".
    See docs/plans/17-detector-framework.md for the detector framework.
    """
    if state is None:
        cdir = _candidate_dir(candidate_id)
        state_file = cdir / "state.yaml"
        if state_file.exists():
            with open(state_file) as f:
                state = load_yaml(f) or {}
        else:
            return list(agent_names)

    eval_data = state.get("eval", {})
    crew_data = eval_data.get(crew, {})
    agents = crew_data.get("agents", {})

    needed = []
    for name in agent_names:
        prov = agents.get(name)
        if not prov:
            needed.append(name)
            continue

        # Plan 18 F1: prefer transitive input_hash check when available
        stored_input_hash = prov.get("input_hash")
        if crew_obj is not None and stored_input_hash is not None:
            try:
                expected = crew_obj.agent_input_hash(name, state)
            except Exception:
                expected = None
            if expected is None:
                # Parent provenance missing — can't compute. Treat as
                # blocked: don't return as "needs eval" because F4 will
                # gate on dep validation in the worker. Skip silently.
                continue
            if stored_input_hash != expected:
                needed.append(name)  # transitive change → stale
            # else: input_hash matches → done. Skip the legacy checks.
            continue

        # Legacy / backward compat path: compare config_hash directly
        if prov.get("config_hash") != current_hashes.get(name):
            needed.append(name)  # config changed, stale eval
        elif prov.get("overall_score") is None and "detected" not in prov:
            needed.append(name)  # neither scorer nor detector signal stored
    return needed


# Plan 18 P9 cleanup: _legacy_load_evaluations removed.
