"""Learn rejection preferences from Greenhouse history.

Analyzes candidates rejected by a specific user to identify patterns:
- Common traits of rejected candidates (negative signals)
- Candidates who were NOT rejected and advanced (positive signals)
- Generates a preference profile that agents can use for scoring

Derived hiring history belongs to the private data tree.
"""

import argparse
import json
import logging
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.config import CANDIDATES_DIR, GLIMPSE_DATA_DIR
from src.candidate_paths import get_resume_text as _get_resume_text_by_id
from src.models.candidate import Candidate, load_all_candidates, load_candidate_yaml

logger = logging.getLogger(__name__)

PREFERENCES_DIR = GLIMPSE_DATA_DIR / "preferences"

ANALYSIS_PROMPT = """You are analyzing hiring decisions to learn preferences. Today is {today}.

Below are two sets of candidates for {job_category} positions:

## REJECTED candidates (rejected by the hiring manager):
{rejected_summaries}

## ADVANCED candidates (still in process or hired):
{advanced_summaries}

Analyze the patterns and return ONLY valid JSON:
{{
  "negative_signals": [
    "Signal that appears frequently in rejected candidates but not in advanced ones",
    ...
  ],
  "positive_signals": [
    "Signal that appears frequently in advanced candidates but not in rejected ones",
    ...
  ],
  "rejection_patterns": {{
    "common_traits": ["trait1", ...],
    "common_weaknesses": ["weakness1", ...],
    "overrepresented_backgrounds": ["background1", ...]
  }},
  "advancement_patterns": {{
    "common_strengths": ["strength1", ...],
    "valued_experience": ["experience1", ...],
    "valued_skills": ["skill1", ...]
  }},
  "bias_warnings": [
    "Any patterns that might indicate bias rather than merit-based decisions",
    ...
  ],
  "summary": "2-3 sentence summary of what the hiring manager appears to value and reject"
}}

IMPORTANT: Focus on professional qualifications and work quality.
Flag any patterns that could indicate nationality, gender, age, or
other protected-characteristic bias — these should go in bias_warnings.
"""


def build_candidate_summary(candidate: Candidate, resume_text: str) -> str:
    """Build a concise summary for preference analysis."""
    parts = [f"ID: {candidate.id}"]
    if candidate.headline:
        parts.append(f"Headline: {candidate.headline}")
    if candidate.title:
        parts.append(f"Title: {candidate.title}")
    if candidate.company:
        parts.append(f"Company: {candidate.company}")
    if candidate.schools:
        parts.append(f"Schools: {', '.join(candidate.schools[:3])}")
    if candidate.companies:
        parts.append(f"Past companies: {', '.join(candidate.companies[:5])}")
    if candidate.skills:
        parts.append(f"Skills: {', '.join(candidate.skills[:10])}")

    # Add brief resume excerpt if no enriched data
    if not candidate.skills and resume_text:
        parts.append(f"Resume excerpt: {resume_text[:500]}")

    for app in candidate.applications:
        parts.append(f"Applied: {app.status.value}, Stage: {app.stage_name or 'N/A'}")
        if app.rejected_by:
            parts.append(f"Rejected by: {app.rejected_by}")

    return "\n".join(parts)


def collect_rejection_data(
    rejector_name: str,
    job_category: str | None = None,
) -> tuple[list[Candidate], list[Candidate]]:
    """Collect rejected and advanced candidates.

    Returns (rejected_by_user, advanced).
    """
    candidates = load_all_candidates(CANDIDATES_DIR)

    rejected = []
    advanced = []

    for c in candidates:
        # Filter by job category if specified
        if job_category:
            app_categories = set()
            for app in c.applications:
                # Simple heuristic based on job_id ranges
                app_categories.add(app.job_id)
            # Skip if no matching applications (we'd need job config mapping here)

        has_rejection_by_user = False
        has_advancement = False

        for app in c.applications:
            if app.rejected_by and rejector_name in app.rejected_by:
                has_rejection_by_user = True
            if app.status.value in ("in_process", "hired"):
                has_advancement = True

        if has_rejection_by_user:
            rejected.append(c)
        elif has_advancement:
            advanced.append(c)

    return rejected, advanced


def _build_summaries(candidates: list[Candidate]) -> list[str]:
    summaries = []
    for c in candidates:
        resume_text = _get_resume_text_by_id(c.id)[:500]
        summaries.append(build_candidate_summary(c, resume_text))
    return summaries


def _call_claude(prompt: str) -> dict:
    from src.llm import call as llm_call
    response = llm_call(prompt, step="preference_learning").strip()
    if "```json" in response:
        start = response.index("```json") + 7
        end = response.index("```", start)
        response = response[start:end].strip()
    elif "{" in response:
        brace_start = response.index("{")
        depth = 0
        for i in range(brace_start, len(response)):
            if response[i] == "{":
                depth += 1
            elif response[i] == "}":
                depth -= 1
                if depth == 0:
                    response = response[brace_start : i + 1]
                    break
    return json.loads(response)


def analyze_preferences_batch(
    rejected: list[Candidate],
    advanced: list[Candidate],
    job_category: str = "engineering",
    batch_size: int = 200,
) -> dict:
    """Analyze ALL candidates in batches, then merge findings."""
    # pipeline_status removed
    def update_stage(*a, **kw): pass  # no-op stub

    total_batches = max(
        (len(rejected) + batch_size - 1) // batch_size,
        (len(advanced) + batch_size - 1) // batch_size,
    )

    update_stage("preference_learning", state="running",
                total_items=len(rejected) + len(advanced), processed_items=0)

    batch_results = []
    for i in range(0, max(len(rejected), len(advanced)), batch_size):
        rej_batch = rejected[i:i + batch_size]
        adv_batch = advanced[i:i + batch_size]

        if not rej_batch and not adv_batch:
            break

        batch_num = i // batch_size + 1
        logger.info("Analyzing batch %d/%d (%d rejected, %d advanced)",
                    batch_num, total_batches, len(rej_batch), len(adv_batch))
        update_stage("preference_learning", processed_items=i,
                    message=f"Batch {batch_num}/{total_batches}")

        rej_summaries = _build_summaries(rej_batch)
        adv_summaries = _build_summaries(adv_batch)

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        prompt = ANALYSIS_PROMPT.format(
            today=today,
            job_category=job_category,
            rejected_summaries="\n\n---\n\n".join(rej_summaries),
            advanced_summaries="\n\n---\n\n".join(adv_summaries),
        )

        try:
            result = _call_claude(prompt)
            batch_results.append(result)
        except Exception as e:
            logger.error("Batch %d failed: %s", batch_num, e)

    # Merge all batch results
    if not batch_results:
        return {}

    if len(batch_results) == 1:
        merged = batch_results[0]
    else:
        logger.info("Merging %d batch results...", len(batch_results))
        merge_prompt = f"""You analyzed hiring decisions in {len(batch_results)} batches.
Merge these batch results into one consolidated analysis.

Batch results:
{json.dumps(batch_results, indent=2)}

Return the same JSON structure but with merged, deduplicated findings.
Remove duplicate signals. Keep the strongest/most-repeated patterns.
Consolidate bias_warnings."""

        merged = _call_claude(merge_prompt)

    total = len(rejected) + len(advanced)
    update_stage("preference_learning", state="completed",
                processed_items=total, progress=100,
                message=f"Analyzed {len(rejected)} rejected + {len(advanced)} advanced")

    return merged


def analyze_preferences(
    rejected: list[Candidate],
    advanced: list[Candidate],
    job_category: str = "engineering",
    max_samples: int = 50,
) -> dict:
    """Analyze preferences — delegates to batch version."""
    return analyze_preferences_batch(rejected, advanced, job_category, batch_size=max_samples)


def save_preferences(preferences: dict, name: str = "reviewer-rejections") -> Path:
    """Save learned preferences to glimpse-data/preferences/."""
    PREFERENCES_DIR.mkdir(parents=True, exist_ok=True)

    output = {
        "name": name,
        "source": "greenhouse_rejection_analysis",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        **preferences,
    }

    path = PREFERENCES_DIR / f"{name}.yaml"
    with open(path, "w") as f:
        yaml.dump(output, f, default_flow_style=False, sort_keys=False)

    logger.info("Saved preferences to %s", path)
    return path


def run_preference_learning(
    rejector_name: str,
    max_samples: int = 50,
) -> dict:
    """Full pipeline: collect data, analyze, save preferences."""
    logger.info("Collecting rejection data for %s...", rejector_name)
    rejected, advanced = collect_rejection_data(rejector_name)
    logger.info("Found %d rejected, %d advanced candidates", len(rejected), len(advanced))

    if not rejected:
        logger.warning("No rejections found for %s", rejector_name)
        return {}

    logger.info("Analyzing patterns (sampling %d from each set)...", max_samples)
    preferences = analyze_preferences(rejected, advanced, max_samples=max_samples)

    logger.info("Summary: %s", preferences.get("summary", ""))
    logger.info("Negative signals: %s", preferences.get("negative_signals", []))
    logger.info("Positive signals: %s", preferences.get("positive_signals", []))

    if preferences.get("bias_warnings"):
        logger.warning("BIAS WARNINGS: %s", preferences["bias_warnings"])

    path = save_preferences(preferences)
    logger.info("Preferences saved to %s", path)

    return preferences


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    parser = argparse.ArgumentParser(description="Learn preferences from GH rejections")
    parser.add_argument("--rejector", required=True, help="Name of the rejector")
    parser.add_argument("--samples", type=int, default=50, help="Max samples per set")
    args = parser.parse_args()

    run_preference_learning(rejector_name=args.rejector, max_samples=args.samples)
