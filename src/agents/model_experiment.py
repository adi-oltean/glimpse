"""Model experimentation: compare evaluation quality across models.

Runs the same evaluation with different models/configurations on a sample
of candidates and generates a comparison report.

Usage:
  python -m src.agents.model_experiment --sample 20
"""

import argparse
import json
import logging
import statistics
from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.config import CANDIDATES_DIR, LOGS_DIR, load_job_configs
from src.models.candidate import load_all_candidates, load_candidate_yaml
from src.agents.runner import (
    build_candidate_profile,
    build_agent_prompt,
    get_resume_text,
    parse_agent_response,
)
from src.agent_crews import load_agent_crew
from src.llm import call as llm_call
# pipeline_status removed

logger = logging.getLogger(__name__)

EXPERIMENTS_DIR = LOGS_DIR / "experiments"


def run_single_eval(agent_config, candidate, resume_text, job_category, model, blind):
    """Run one agent on one candidate with a specific model."""
    profile = build_candidate_profile(candidate, resume_text, blind=blind)
    prompt = build_agent_prompt(agent_config, profile, job_category)

    response = llm_call(
        prompt,
        model=model,
        step=f"experiment_{model.split('-')[1]}",
        candidate_id=str(candidate.id),
    )

    evaluation, extracted = parse_agent_response(
        response, agent_config, candidate.id, blind
    )
    return evaluation, extracted


def compare_scores(eval_a, eval_b):
    """Compare two evaluations, return agreement metrics."""
    if not eval_a.scores or not eval_b.scores:
        return {"agreement": 0, "dimensions": {}}

    dims = set(eval_a.scores.keys()) | set(eval_b.scores.keys())
    diffs = {}
    for dim in dims:
        a = eval_a.scores.get(dim, 0)
        b = eval_b.scores.get(dim, 0)
        diffs[dim] = {"a": a, "b": b, "diff": abs(a - b)}

    overall_diff = abs((eval_a.overall_score or 0) - (eval_b.overall_score or 0))
    avg_diff = statistics.mean(d["diff"] for d in diffs.values()) if diffs else 0

    # Tier agreement
    def score_to_tier(s):
        if s >= 8.0: return "top"
        if s >= 6.5: return "above_average"
        if s >= 4.5: return "average"
        if s >= 2.5: return "below_average"
        return "flagged"

    tier_a = score_to_tier(eval_a.overall_score or 0)
    tier_b = score_to_tier(eval_b.overall_score or 0)

    return {
        "overall_diff": overall_diff,
        "avg_dim_diff": round(avg_diff, 2),
        "tier_agree": tier_a == tier_b,
        "tier_a": tier_a,
        "tier_b": tier_b,
        "dimensions": diffs,
    }


def run_experiment(
    sample_size: int = 20,
    agent_crew_name: str = "v2-default",
    primary_model: str = "claude-sonnet-4-20250514",
    reference_model: str = "claude-opus-4-20250514",
    reference_sample: int = 5,
):
    """Run the experiment and generate a report."""
    agent_crew = load_agent_crew(agent_crew_name)
    job_configs = load_job_configs()
    job_id_to_cat = {}
    for jc in job_configs:
        for jid in jc.greenhouse_job_ids:
            job_id_to_cat[jid] = jc.category

    # Pick candidates that have resumes
    all_candidates = load_all_candidates(CANDIDATES_DIR)
    with_resume = [c for c in all_candidates if get_resume_text(c)]
    sample = with_resume[:sample_size]
    reference_subset = sample[:reference_sample]

    l1_agents = {n: c for n, c in agent_crew.agents.items() if c.get("layer") == "L1"}
    agent_names = list(l1_agents.keys())

    model_short = primary_model.split("-")[1]  # e.g., "sonnet" or "haiku"
    stage_name = f"experiment_{model_short}"

    logger.info("Experiment: %d candidates, %d agents, primary=%s, reference=%s (on %d)",
               len(sample), len(agent_names), primary_model, reference_model, reference_sample)

    total_calls = len(sample) * len(agent_names)
    # update_stage removed

    results = []
    calls_done = 0

    for i, candidate in enumerate(sample):
        resume_text = get_resume_text(candidate)
        job_cat = "engineering"
        for app in candidate.applications:
            if app.job_id in job_id_to_cat:
                job_cat = job_id_to_cat[app.job_id]
                break

        candidate_result = {
            "candidate_id": candidate.id,
            "name": f"{candidate.first_name} {candidate.last_name}",
            "agents": {},
        }

        for agent_name in agent_names:
            agent_config = l1_agents[agent_name]
            agent_result = {}

            # Primary model — blind
            logger.info("[%d/%d] %s / %s (blind, %s)",
                       i + 1, len(sample), candidate.id, agent_name, primary_model)
            try:
                eval_primary, _ = run_single_eval(
                    agent_config, candidate, resume_text, job_cat,
                    model=primary_model, blind=True,
                )
                agent_result["primary_blind"] = {
                    "model": primary_model,
                    "overall": eval_primary.overall_score,
                    "scores": eval_primary.scores,
                }
            except Exception as e:
                logger.error("Primary blind failed: %s", e)
                agent_result["primary_blind"] = {"error": str(e)}

            calls_done += 1

            # Reference model — only for reference subset
            if candidate in reference_subset:
                # Non-blind with primary
                logger.info("[%d/%d] %s / %s (non-blind, %s)",
                           i + 1, len(sample), candidate.id, agent_name, primary_model)
                try:
                    eval_nonblind, _ = run_single_eval(
                        agent_config, candidate, resume_text, job_cat,
                        model=primary_model, blind=False,
                    )
                    agent_result["primary_nonblind"] = {
                        "model": primary_model,
                        "overall": eval_nonblind.overall_score,
                        "scores": eval_nonblind.scores,
                    }
                except Exception as e:
                    agent_result["primary_nonblind"] = {"error": str(e)}

                # Blind with reference (Opus)
                logger.info("[%d/%d] %s / %s (blind, %s)",
                           i + 1, len(sample), candidate.id, agent_name, reference_model)
                try:
                    eval_ref, _ = run_single_eval(
                        agent_config, candidate, resume_text, job_cat,
                        model=reference_model, blind=True,
                    )
                    agent_result["reference_blind"] = {
                        "model": reference_model,
                        "overall": eval_ref.overall_score,
                        "scores": eval_ref.scores,
                    }

                    # Compare primary vs reference
                    comparison = compare_scores(eval_primary, eval_ref)
                    agent_result["comparison"] = comparison
                except Exception as e:
                    agent_result["reference_blind"] = {"error": str(e)}

            candidate_result["agents"][agent_name] = agent_result

        results.append(candidate_result)

    # Generate report
    report = generate_report(results, primary_model, reference_model, reference_sample)

    # Save
    EXPERIMENTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    report_path = EXPERIMENTS_DIR / f"experiment_{ts}.yaml"
    with open(report_path, "w") as f:
        yaml.dump(report, f, default_flow_style=False, sort_keys=False)

    conclusion = report.get("summary", {}).get("conclusion", "")

    logger.info("Report saved to %s", report_path)
    print_report(report)

    return report


def generate_report(results, primary_model, reference_model, reference_sample):
    """Generate summary statistics from experiment results."""
    # Collect all comparisons
    all_diffs = []
    tier_agreements = 0
    tier_total = 0

    for r in results:
        for agent_name, ar in r["agents"].items():
            comp = ar.get("comparison")
            if comp and "overall_diff" in comp:
                all_diffs.append(comp["overall_diff"])
                tier_total += 1
                if comp.get("tier_agree"):
                    tier_agreements += 1

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "primary_model": primary_model,
        "reference_model": reference_model,
        "total_candidates": len(results),
        "reference_sample_size": reference_sample,
        "summary": {},
        "results": results,
    }

    if all_diffs:
        report["summary"] = {
            "avg_score_diff": round(statistics.mean(all_diffs), 2),
            "max_score_diff": round(max(all_diffs), 2),
            "median_score_diff": round(statistics.median(all_diffs), 2),
            "tier_agreement_pct": round(tier_agreements / tier_total * 100, 1) if tier_total else 0,
            "tier_agreements": tier_agreements,
            "tier_total": tier_total,
            "conclusion": "",
        }

        avg = report["summary"]["avg_score_diff"]
        tier_pct = report["summary"]["tier_agreement_pct"]

        if avg < 1.0 and tier_pct >= 90:
            report["summary"]["conclusion"] = f"{primary_model} is a good substitute — avg diff {avg}, tier agreement {tier_pct}%"
        elif avg < 2.0 and tier_pct >= 75:
            report["summary"]["conclusion"] = f"{primary_model} is acceptable — avg diff {avg}, tier agreement {tier_pct}%"
        else:
            report["summary"]["conclusion"] = f"{primary_model} shows significant divergence — avg diff {avg}, tier agreement {tier_pct}%"

    return report


def print_report(report):
    """Print a human-readable summary."""
    s = report.get("summary", {})
    print("\n" + "=" * 60)
    print("MODEL EXPERIMENT REPORT")
    print("=" * 60)
    print(f"Primary:   {report['primary_model']}")
    print(f"Reference: {report['reference_model']}")
    print(f"Candidates: {report['total_candidates']} (reference sample: {report['reference_sample_size']})")
    print()
    if s:
        print(f"Avg score diff:     {s.get('avg_score_diff', '?')}")
        print(f"Max score diff:     {s.get('max_score_diff', '?')}")
        print(f"Median score diff:  {s.get('median_score_diff', '?')}")
        print(f"Tier agreement:     {s.get('tier_agreement_pct', '?')}% ({s.get('tier_agreements', 0)}/{s.get('tier_total', 0)})")
        print()
        print(f"Conclusion: {s.get('conclusion', 'N/A')}")
    print("=" * 60)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    parser = argparse.ArgumentParser(description="Model comparison experiment")
    parser.add_argument("--sample", type=int, default=20, help="Candidates for primary model")
    parser.add_argument("--reference-sample", type=int, default=5, help="Candidates for Opus comparison")
    parser.add_argument("--primary", default="claude-sonnet-4-20250514", help="Primary model")
    parser.add_argument("--reference", default="claude-opus-4-20250514", help="Reference model")
    parser.add_argument("--set", default="v2-default", help="Agent crew name")
    args = parser.parse_args()

    run_experiment(
        sample_size=args.sample,
        agent_crew_name=args.set,
        primary_model=args.primary,
        reference_model=args.reference,
        reference_sample=args.reference_sample,
    )
