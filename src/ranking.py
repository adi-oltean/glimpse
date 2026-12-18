"""Candidate ranking methods.

Supports multiple ranking strategies:
- weighted_average: traditional weighted mean of agent scores
- lexicase: lexicase selection — finds candidates exceptional on specific dimensions
- pareto: Pareto front — non-dominated candidates representing optimal tradeoffs

All methods can run side-by-side for comparison.
"""

import logging
import random
from collections import defaultdict
from pathlib import Path

import yaml

from src.candidate_paths import evaluations_dir as _evaluations_dir

logger = logging.getLogger(__name__)


def load_candidate_scores(candidate_id: int, crew: str = "v2-default") -> dict[str, dict[str, float]]:
    """Load all evaluation scores for a candidate.

    Returns: {agent_name: {dimension: score, ...}, ...}

    Delegates to centralized eval_reader.
    """
    from src.eval_reader import load_scores
    return load_scores(candidate_id, crew=crew)


def _legacy_load_candidate_scores(candidate_id: int) -> dict[str, dict[str, float]]:
    """Legacy: direct YAML file reading. Kept for backward compat during migration."""
    eval_dir = _evaluations_dir(candidate_id)
    if not eval_dir.exists():
        return {}
    return _load_scores_from_yaml(eval_dir)


def _load_scores_from_yaml(eval_dir) -> dict[str, dict[str, float]]:
    """Parse YAML eval files to extract scores. Slow — prefer scores.json cache."""
    scores = {}
    loaded_agents = set()
    for prefer_blind in (False, True):
        for path in eval_dir.glob("*.yaml"):
            name = path.stem
            is_blind = "_blind" in name
            if is_blind != prefer_blind:
                continue
            clean = name.replace("_blind", "")
            parts = clean.rsplit("_", 1)
            has_hash = len(parts) == 2 and len(parts[1]) == 8 and all(c in "0123456789abcdef" for c in parts[1])
            agent_base = parts[0] if has_hash else clean
            if not has_hash:
                hashed = list(eval_dir.glob(f"{agent_base}_????????{'_blind' if is_blind else ''}.yaml"))
                if hashed:
                    continue
            if agent_base in loaded_agents:
                continue
            try:
                with open(path) as f:
                    data = yaml.safe_load(f)
                if data and data.get("scores"):
                    agent = data.get("agent_name", agent_base)
                    scores[agent] = data["scores"]
                    loaded_agents.add(agent_base)
            except Exception:
                pass
    return scores


def weighted_average_rank(
    candidate_scores: dict[int, dict[str, dict[str, float]]],
    agent_weights: dict[str, float] | None = None,
) -> list[dict]:
    """Rank candidates by weighted average of agent overall scores.

    Returns list of {candidate_id, score, tier} sorted by score desc.
    """
    if agent_weights is None:
        agent_weights = {
            "advocate-work-history": 0.30,
            "advocate-education": 0.15,
            "advocate-projects": 0.25,
            "screener-quality": 0.15,
            "screener-fit": 0.15,
        }

    results = []
    for cid, agents in candidate_scores.items():
        weighted_sum = 0.0
        total_weight = 0.0

        for agent_name, dim_scores in agents.items():
            weight = agent_weights.get(agent_name, 0.1)
            # Use mean of dimensions as agent overall
            if dim_scores:
                agent_avg = sum(dim_scores.values()) / len(dim_scores)
                weighted_sum += agent_avg * weight
                total_weight += weight

        score = weighted_sum / total_weight if total_weight > 0 else 0
        score = round(score, 2)

        if score >= 8.0:
            tier = "top"
        elif score >= 6.5:
            tier = "above_average"
        elif score >= 4.5:
            tier = "average"
        elif score >= 2.5:
            tier = "below_average"
        else:
            tier = "flagged"

        results.append({"candidate_id": cid, "score": score, "tier": tier, "method": "weighted_average"})

    results.sort(key=lambda x: x["score"], reverse=True)
    return results


def lexicase_rank(
    candidate_scores: dict[int, dict[str, dict[str, float]]],
    num_trials: int = 200,
    elite_fraction: float = 0.2,
    seed: int | None = None,
) -> list[dict]:
    """Rank candidates using lexicase selection.

    For each trial:
    1. Randomly order all scoring dimensions
    2. Filter: keep candidates in top elite_fraction% on first dimension
    3. Of remaining, keep top elite_fraction% on second dimension
    4. Continue until one candidate remains or dimensions exhausted
    5. Surviving candidates get +1 to their lexicase score

    Candidates who survive many trials have genuinely exceptional traits.

    Returns list of {candidate_id, lexicase_score, survival_rate, winning_dimensions, ...}
    """
    if seed is not None:
        random.seed(seed)

    # Build flat dimension list: (agent_name, dim_name)
    all_dims = set()
    for agents in candidate_scores.values():
        for agent_name, dims in agents.items():
            for dim_name in dims:
                all_dims.add((agent_name, dim_name))

    all_dims = list(all_dims)
    if not all_dims:
        return []

    # Build score matrix: candidate_id -> {(agent, dim): score}
    matrix = {}
    for cid, agents in candidate_scores.items():
        matrix[cid] = {}
        for agent_name, dims in agents.items():
            for dim_name, score in dims.items():
                matrix[cid][(agent_name, dim_name)] = score

    candidates = list(matrix.keys())
    if not candidates:
        return []

    survival_count = defaultdict(int)
    winning_dims = defaultdict(lambda: defaultdict(int))  # cid -> {dim: count}

    for trial in range(num_trials):
        # Random dimension ordering
        dim_order = list(all_dims)
        random.shuffle(dim_order)

        # Start with all candidates
        remaining = set(candidates)

        last_dim = None
        for dim in dim_order:
            if len(remaining) <= 1:
                break

            # Get scores for remaining candidates on this dimension
            scored = []
            for cid in remaining:
                s = matrix[cid].get(dim, 0)
                scored.append((cid, s))

            # Keep top elite_fraction
            scored.sort(key=lambda x: x[1], reverse=True)
            keep_n = max(1, int(len(scored) * elite_fraction))
            threshold = scored[keep_n - 1][1] if keep_n <= len(scored) else 0

            remaining = {cid for cid, s in scored if s >= threshold}
            last_dim = dim

        # Survivors get credit
        for cid in remaining:
            survival_count[cid] += 1
            if last_dim:
                dim_label = f"{last_dim[0]}:{last_dim[1]}"
                winning_dims[cid][dim_label] += 1

    # Build results
    results = []
    for cid in candidates:
        survived = survival_count.get(cid, 0)
        rate = survived / num_trials

        # Top 3 winning dimensions
        dims = winning_dims.get(cid, {})
        top_dims = sorted(dims.items(), key=lambda x: x[1], reverse=True)[:3]

        results.append({
            "candidate_id": cid,
            "lexicase_score": survived,
            "survival_rate": round(rate, 3),
            "num_trials": num_trials,
            "top_dimensions": [{"dim": d, "wins": w} for d, w in top_dims],
            "method": "lexicase",
        })

    results.sort(key=lambda x: x["lexicase_score"], reverse=True)
    return results


def pareto_rank(
    candidate_scores: dict[int, dict[str, dict[str, float]]],
) -> list[dict]:
    """Rank candidates using Pareto front layers.

    Layer 0 = Pareto front (non-dominated candidates — can't improve one
    dimension without worsening another). Layer 1 = front after removing
    layer 0, etc. Lower layer = better.

    Each candidate on the front represents a different optimal tradeoff.
    """
    import time as _time
    import numpy as np

    # Build score matrix using numpy for vectorized dominance checking
    flat = {}
    all_dims_set = set()
    for cid, agents in candidate_scores.items():
        flat[cid] = {}
        for agent_name, dims in agents.items():
            for dim_name, score in dims.items():
                key = (agent_name, dim_name)
                flat[cid][key] = score
                all_dims_set.add(key)

    all_dims = sorted(all_dims_set)
    if not all_dims or not flat:
        return []

    cids = list(flat.keys())
    n = len(cids)
    k = len(all_dims)

    # Build numpy matrix: (n, k)
    mat = np.zeros((n, k), dtype=np.float32)
    for i, cid in enumerate(cids):
        for j, dim in enumerate(all_dims):
            mat[i, j] = flat[cid].get(dim, 0)

    layers = {}
    remaining_mask = np.ones(n, dtype=bool)
    _pareto_start = _time.time()

    layer_num = 0
    while remaining_mask.any():
        remaining_idx = np.where(remaining_mask)[0]
        sub = mat[remaining_idx]  # (m, k)
        m = len(remaining_idx)

        # Fully vectorized: compute dominance for all pairs at once
        # For large m, chunk to avoid (m, m, k) memory blowup
        is_dominated = np.zeros(m, dtype=bool)
        chunk_size = min(m, 500)

        for start in range(0, m, chunk_size):
            end = min(start + chunk_size, m)
            block = sub[start:end]  # (c, k)
            # block[:, None, :] vs sub[None, :, :] → (c, m, k)
            ge = sub[None, :, :] >= block[:, None, :]
            gt = sub[None, :, :] > block[:, None, :]
            dom = ge.all(axis=2) & gt.any(axis=2)  # (c, m)
            # Zero self-comparisons
            for i in range(end - start):
                dom[i, start + i] = False
            is_dominated[start:end] |= dom.any(axis=1)

        front_local = remaining_idx[~is_dominated]
        for idx in front_local:
            layers[cids[idx]] = layer_num
        remaining_mask[front_local] = False

        elapsed = _time.time() - _pareto_start
        done = n - int(remaining_mask.sum())
        logger.info("Pareto layer %d: %d done (front=%d, remaining=%d, %.1fs)",
                    layer_num, done, len(front_local), int(remaining_mask.sum()), elapsed)

        layer_num += 1
        if layer_num > n:
            for idx in np.where(remaining_mask)[0]:
                layers[cids[idx]] = layer_num
            break

    # For each candidate, find their strongest dimensions (what makes them on the front)
    results = []
    for cid, scores in flat.items():
        # Rank this candidate's dimensions by how they compare to the population
        dim_strengths = []
        for dim in all_dims:
            my_score = scores.get(dim, 0)
            all_scores = [flat[c].get(dim, 0) for c in flat]
            if not all_scores:
                continue
            # Percentile rank
            better_count = sum(1 for s in all_scores if my_score > s)
            percentile = better_count / len(all_scores)
            dim_strengths.append({
                "dim": f"{dim[0]}:{dim[1]}",
                "score": my_score,
                "percentile": round(percentile, 2),
            })

        dim_strengths.sort(key=lambda x: x["percentile"], reverse=True)

        results.append({
            "candidate_id": cid,
            "pareto_layer": layers.get(cid, 999),
            "is_front": layers.get(cid, 999) == 0,
            "top_strengths": dim_strengths[:5],
            "method": "pareto",
        })

    results.sort(key=lambda x: (x["pareto_layer"], -max((s["percentile"] for s in x["top_strengths"]), default=0)))
    return results


def compare_rankings(
    candidate_scores: dict[int, dict[str, dict[str, float]]],
) -> dict:
    """Run all ranking methods and compare.

    Returns candidates with all scores, highlighting disagreements.
    """
    wa_results = weighted_average_rank(candidate_scores)
    lx_results = lexicase_rank(candidate_scores)
    pa_results = pareto_rank(candidate_scores)

    wa_map = {r["candidate_id"]: r for r in wa_results}
    lx_map = {r["candidate_id"]: r for r in lx_results}
    pa_map = {r["candidate_id"]: r for r in pa_results}

    combined = []
    for cid in wa_map:
        wa = wa_map[cid]
        lx = lx_map.get(cid, {})
        pa = pa_map.get(cid, {})

        wa_rank = next((i for i, r in enumerate(wa_results) if r["candidate_id"] == cid), -1)
        lx_rank = next((i for i, r in enumerate(lx_results) if r["candidate_id"] == cid), -1)
        pa_rank = next((i for i, r in enumerate(pa_results) if r["candidate_id"] == cid), -1)

        combined.append({
            "candidate_id": cid,
            "wa_score": wa["score"],
            "wa_tier": wa["tier"],
            "wa_rank": wa_rank + 1,
            "lx_score": lx.get("lexicase_score", 0),
            "lx_survival": lx.get("survival_rate", 0),
            "lx_rank": lx_rank + 1 if lx_rank >= 0 else -1,
            "pa_layer": pa.get("pareto_layer", 999),
            "pa_is_front": pa.get("is_front", False),
            "pa_rank": pa_rank + 1 if pa_rank >= 0 else -1,
            "pa_strengths": pa.get("top_strengths", []),
            "lx_dimensions": lx.get("top_dimensions", []),
            "max_rank_diff": max(
                abs(wa_rank - lx_rank) if lx_rank >= 0 else 0,
                abs(wa_rank - pa_rank) if pa_rank >= 0 else 0,
                abs(lx_rank - pa_rank) if lx_rank >= 0 and pa_rank >= 0 else 0,
            ),
        })

    combined.sort(key=lambda x: x["max_rank_diff"], reverse=True)

    # Pareto front summary
    front_count = sum(1 for r in pa_results if r.get("is_front"))
    num_layers = max((r.get("pareto_layer", 0) for r in pa_results), default=0) + 1

    return {
        "total_candidates": len(combined),
        "pareto_front_size": front_count,
        "pareto_layers": num_layers,
        "top_disagreements": combined[:20],
        "wa_top_10": [wa_results[i]["candidate_id"] for i in range(min(10, len(wa_results)))],
        "lx_top_10": [lx_results[i]["candidate_id"] for i in range(min(10, len(lx_results)))],
        "pa_front": [r["candidate_id"] for r in pa_results if r.get("is_front")][:20],
        "full_ranking": combined,
    }
