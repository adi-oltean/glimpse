"""Aggregator agent library — plan 18 P9 (Q19 / R7) + LLM judge.

An aggregator is an `agent_type: aggregator` agent that consumes the
output of other agents in the same crew and computes a derived score.
Two implementations live here:

- `weighted_average`: pure-function, no LLM call. Dot-products the
  parents' `overall_score` via weights from the agent yaml. Cheap
  and fast, but throws away ~99% of the specialists' output (all
  the per-dimension scores, briefs, key strengths, red flags).

- `llm_judge`: LLM-based synthesis. Reads the FULL parent provenance
  (including per-dimension scores, briefs, key strengths, red flags,
  and detector outputs like `is_intern`) and asks a judge model to
  produce a 4-axis judgment (fit / trust / hardworking / smart), each
  with its own confidence in [0, 1], plus a multi-sentence synthesis
  and evidence citations. See `docs/plans/19-llm-judge-aggregator.md`.

`eval_agent.py` dispatches to either when an agent's
`type == "aggregator"` — the `aggregation:` yaml field picks which.

Each function takes:
- `agent_config`: the aggregator's yaml dict (weights/tier cutoffs for
  `weighted_average`; model/prompt_path/version for `llm_judge`)
- `parent_provenance`: dict of {parent_agent_name: provenance_entry}
                       where each entry has `overall_score`, `scores`, etc.

And returns an aggregator result dict with the same shape as a scoring
agent's evaluation: `overall_score`, `scores`, `brief`, `tier`. The
`scores` field of an aggregator's result holds parent breakdowns (for
weighted_average) or the 4 axis scores (for llm_judge); the `tier` field
is computed from the overall_score via the agent's `tiers:` config.

`llm_judge` additionally returns `confidences`, `evidence`, `_cost`,
and `_model` in the result dict. `eval_agent.py` reads `_cost` and
`_model` from the result to surface LLM cost on the costs page, and
merges `confidences` + `evidence` into the per-agent provenance block.

GIGO at the aggregation boundary
--------------------------------
Aggregators are all-or-nothing. If ANY declared parent is missing,
null-scored, or has a known synth-data shape from the pre-plan-18
lenient validator era, `weighted_average` raises `AggregatorRefused`
rather than silently skipping the parent and producing a confidently
wrong number. The caller (eval_agent.py) catches the exception and
records a failed provenance entry so the operator can see which
parent broke and fix the underlying data.

Synth shapes that are refused (see `_is_synth_shape`):
- `scores` dict missing or non-dict
- `scores` dict empty (the screen.py S6/S7/S8 fallback)
- All scoring dimensions exactly `0.0` (impossible from a real LLM)
- All scoring dimensions exactly `5.0` (the lenient validator S1
  default-fill on missing dimensions)

See `docs/specs/execution-model.md` R7 and
`docs/plans/18-execution-model-fixes.md` Q19.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class AggregatorRefused(ValueError):
    """Raised by an aggregator when one of its declared parents is
    missing, null, or has a synth-shaped provenance entry. The caller
    should NOT retry — the underlying data is broken and needs
    operator intervention (re-run the parent agent, drop the
    candidate, or fix the synth entry).
    """
    pass


# ---- parent validation -----------------------------------------------------


def _is_synth_shape(scores, overall: float) -> tuple[bool, str]:
    """Detect well-known synth signatures from the lenient validator era.

    Returns `(is_synth, reason)`. `reason` is a short human-readable
    string suitable for inclusion in an error message.
    """
    if scores is None:
        return True, "scores dict missing"
    if not isinstance(scores, dict):
        return True, f"scores is {type(scores).__name__}, not dict"
    if not scores:
        # Empty scores dict + any overall is the screen.py S6/S7/S8
        # fallback the lenient validator used to write on parse failure.
        return True, "scores dict is empty"
    # All-zero scoring dims is impossible from a real LLM, even with a
    # legitimate overall_score of 0. Plan 18 P3.5 audit was supposed
    # to clean these up; if one slips through, refuse.
    all_zero = all(
        isinstance(v, (int, float)) and float(v) == 0.0
        for v in scores.values()
    )
    if all_zero:
        return True, "all scoring dimensions are exactly 0.0"
    # All-5.0 was the S1/S4 lenient default-fill on missing dimensions.
    all_five = all(
        isinstance(v, (int, float)) and float(v) == 5.0
        for v in scores.values()
    )
    if all_five:
        return True, "all scoring dimensions are exactly 5.0"
    return False, ""


def _validate_parent(parent_name: str, prov) -> None:
    """Raise `AggregatorRefused` if this parent isn't valid input.

    Implements GIGO at the aggregation boundary. Every declared parent
    must be present (non-empty dict), have a numeric overall_score, AND
    have non-synth-shaped scoring data.
    """
    if not prov or not isinstance(prov, dict):
        raise AggregatorRefused(
            f"parent {parent_name!r}: provenance missing or empty"
        )
    if "detected" in prov:
        # Detector parents don't have an overall_score by design (they
        # write a `detected` boolean instead). An aggregator that lists
        # a detector in `deps:` is a config error — fail loudly so it's
        # caught at the first run rather than silently averaging None.
        raise AggregatorRefused(
            f"parent {parent_name!r}: detector-type parents are not "
            f"supported by weighted_average; remove from deps or use a "
            f"scoring agent"
        )
    overall = prov.get("overall_score")
    if overall is None:
        raise AggregatorRefused(
            f"parent {parent_name!r}: overall_score is None"
        )
    try:
        overall_f = float(overall)
    except (TypeError, ValueError):
        raise AggregatorRefused(
            f"parent {parent_name!r}: overall_score is not numeric "
            f"({overall!r})"
        )
    is_synth, reason = _is_synth_shape(prov.get("scores"), overall_f)
    if is_synth:
        raise AggregatorRefused(
            f"parent {parent_name!r}: synth-shaped data ({reason}, "
            f"overall_score={overall_f})"
        )


# ---- tier mapping ----------------------------------------------------------


def _tier_for_score(score: float, tiers_config: dict) -> str:
    """Map a numeric score to a tier label using the agent's `tiers:` config.

    The config is a dict like:
        tiers:
          top:           {min_score: 8.0}
          above_average: {min_score: 6.5}
          average:       {min_score: 4.5}
          below_average: {min_score: 2.5}
          flagged:       {min_score: 0.0}

    Tiers are checked in descending order of min_score. The first tier
    whose `min_score` is `<= score` wins. Returns "" if no tier matches
    (defensive — shouldn't happen if the config is well-formed).
    """
    if not tiers_config:
        return ""
    # Sort tiers by min_score descending; pick the first that fits
    sorted_tiers = sorted(
        tiers_config.items(),
        key=lambda item: (item[1] or {}).get("min_score", 0),
        reverse=True,
    )
    for tier_name, t in sorted_tiers:
        if score >= (t or {}).get("min_score", 0):
            return tier_name
    return ""


# ---- weighted average ------------------------------------------------------


def weighted_average(agent_config: dict,
                     parent_provenance: dict[str, dict]) -> dict:
    """Standard weighted average of parent agents' `overall_score`.

    Config fields read:
    - `weights`: {parent_agent_name: weight}. Parents not listed default
      to weight 0.1.
    - `tiers`: {tier_name: {min_score: float}} — see `_tier_for_score`.

    GIGO: every parent in `parent_provenance` is validated up front
    via `_validate_parent`. If ANY parent is missing, null-scored, or
    has a synth-shaped scoring entry, the function raises
    `AggregatorRefused`. There is no "partial average" — refusal is
    all-or-nothing so the operator sees the broken parent immediately
    instead of getting a confidently wrong number derived from
    silently-skipped inputs.
    """
    weights = agent_config.get("weights") or {}
    tiers_config = agent_config.get("tiers") or {}

    # GIGO pre-pass: validate every declared parent before computing.
    # We pass `parent_provenance.items()` in iteration order; the
    # caller (eval_agent.py) builds this dict from the agent's `deps:`
    # field, so the iteration order is the dep order.
    for parent_name, prov in parent_provenance.items():
        _validate_parent(parent_name, prov)

    weighted_sum = 0.0
    total_weight = 0.0
    breakdowns: dict[str, float] = {}

    for parent_name, prov in parent_provenance.items():
        # Validated above — values are guaranteed numeric and non-synth.
        score = float(prov["overall_score"])
        weight = float(weights.get(parent_name, 0.1))
        weighted_sum += score * weight
        total_weight += weight
        breakdowns[parent_name] = score

    if total_weight == 0:
        # No parent had positive weight. This is a config error
        # (the weights dict zeros out every dep), not a data error.
        raise AggregatorRefused(
            f"no parent has positive weight; check the agent's "
            f"weights config (parents={sorted(parent_provenance)}, "
            f"weights={weights})"
        )

    overall = round(weighted_sum / total_weight, 2)
    # Auditable brief: lists every parent's contribution so an operator
    # can verify the math without spelunking through state.yaml.
    contribution_strs = [
        f"{name}={breakdowns[name]:.2f}*{float(weights.get(name, 0.1)):.2f}"
        for name in sorted(breakdowns)
    ]
    return {
        "overall_score": overall,
        "scores": breakdowns,
        "tier": _tier_for_score(overall, tiers_config),
        "brief": (
            f"weighted_average of {len(breakdowns)} parents = "
            f"{overall:.2f} | " + " + ".join(contribution_strs)
        ),
    }


# ============================================================================
# llm_judge: LLM-based synthesis aggregator
# ============================================================================
#
# The weighted_average aggregator reduces every specialist to one float
# (their `overall_score`) and throws away per-dimension scores, briefs,
# key strengths, red flags, and detector outputs. The LLM judge reads
# ALL of that structured evidence and produces a richer 4-axis judgment.
#
# Schema the judge MUST produce (strict — parser raises on deviation):
#
#   {
#     "fit_score":              float in [0, 10],
#     "fit_confidence":         float in [0, 1],
#     "trust_score":            float in [0, 10],
#     "trust_confidence":       float in [0, 1],
#     "hardworking_score":      float in [0, 10],
#     "hardworking_confidence": float in [0, 1],
#     "smart_score":            float in [0, 10],
#     "smart_confidence":       float in [0, 1],
#     "synthesis":              "5-10 sentence narrative (>=200 chars)
#                                citing at least 2 specialists by name",
#     "evidence": [
#       {"axis": "trust|hardworking|smart|fit",
#        "from": "<one of the parent agent names>",
#        "quote": "<string, ≤200 chars>"}
#     ]
#   }


# Axis names are a closed set — validated against evidence entries.
_JUDGE_AXES = ("fit", "trust", "hardworking", "smart")

# Minimum length for the synthesis text. Forces the judge to actually
# write a narrative instead of "ok candidate."
_MIN_SYNTHESIS_CHARS = 200

# How many specialist agent names the synthesis must mention. Prevents
# the judge from fabricating a judgment without reading the inputs.
_MIN_SPECIALIST_CITATIONS = 2


def _is_detector_parent_name(parent_name: str) -> bool:
    """Convention: any agent whose name begins with `detector-` is a
    detector-type agent. Used to distinguish legacy detector shells
    (no `detected` key, no `overall_score` — placeholder provenance
    from before the detector framework was populated) from scoring
    agents with missing data (which must be refused).
    """
    return parent_name.startswith("detector-")


def _is_legacy_detector_shell(prov: dict) -> bool:
    """A legacy detector shell is a placeholder provenance entry that
    was written before the detector framework populated real fields.
    Shape: has metadata (config_hash, config_path, output_path, etc.)
    but no `detected` key, no `overall_score`, no real `scores`.

    These exist on older candidates in the wild. The detector worker
    will re-run them eventually via `agents_needing_eval` (which
    returns any detector parent with no `detected` and no
    `overall_score`). The judge should NOT reject them as broken
    data — they're transient and the aggregator can run without the
    detector signal (the judge still has 5 scoring specialists).
    """
    if "detected" in prov:
        return False  # real detector data (or invalid — checked elsewhere)
    overall = prov.get("overall_score")
    if overall is not None:
        return False  # has scoring data, treat as scoring agent
    # No `detected` and no `overall_score` — unpopulated shell.
    return True


def _validate_parent_for_judge(parent_name: str, prov) -> None:
    """LLM-judge variant of `_validate_parent`. Same GIGO predicates
    as the weighted_average validator, but handles detector parents:

    - ACCEPTS detector parents with valid `detected` bool — the LLM
      reads `is_intern: true/false` and incorporates it into its
      reasoning.
    - ACCEPTS detector parents that are legacy placeholder shells
      (name starts with `detector-`, no `detected` field, no
      `overall_score`) — treated as "detector hasn't populated yet".
      `_build_judge_prompt` omits these from the prompt, so the
      judge runs with 5 scoring specialists and a "(none)" detector
      section. The detector worker will re-run them separately and
      the judge will rerun too via the next input_hash tick.
    - REFUSES detector parents with non-boolean `detected` (e.g.,
      `detected="maybe"` or `detected=None`).
    - REFUSES scoring parents that are missing data, null-scored,
      non-numeric, or synth-shaped. A scoring agent with no
      `overall_score` is a real "not ready" state and blocks the
      judge.
    """
    if not prov or not isinstance(prov, dict):
        raise AggregatorRefused(
            f"parent {parent_name!r}: provenance missing or empty"
        )
    if "detected" in prov:
        # Detector parent with populated data — must be a valid bool.
        detected = prov.get("detected")
        if not isinstance(detected, bool):
            raise AggregatorRefused(
                f"parent {parent_name!r}: detector entry has non-boolean "
                f"`detected` ({detected!r})"
            )
        # Detector parent accepted — no overall_score / scores required.
        return
    if _is_detector_parent_name(parent_name) and _is_legacy_detector_shell(prov):
        # Legacy detector shell — will be omitted from the prompt
        # by `_build_judge_prompt`. Not refused; the judge can run
        # without the detector signal.
        return
    # Scoring-agent path: same as weighted_average's _validate_parent.
    overall = prov.get("overall_score")
    if overall is None:
        raise AggregatorRefused(
            f"parent {parent_name!r}: overall_score is None"
        )
    try:
        overall_f = float(overall)
    except (TypeError, ValueError):
        raise AggregatorRefused(
            f"parent {parent_name!r}: overall_score is not numeric "
            f"({overall!r})"
        )
    is_synth, reason = _is_synth_shape(prov.get("scores"), overall_f)
    if is_synth:
        raise AggregatorRefused(
            f"parent {parent_name!r}: synth-shaped data ({reason}, "
            f"overall_score={overall_f})"
        )


def _format_parent_for_judge(name: str, prov: dict) -> str:
    """Format one parent's provenance as a Markdown block for the
    judge prompt. Kept intentionally compact — we want structured
    evidence, not a repeat of the whole resume."""
    lines = [f"## {name}"]
    # Detector parents are formatted specially.
    if "detected" in prov:
        detected = prov.get("detected")
        reason = prov.get("reason") or ""
        confidence = prov.get("confidence") or ""
        lines.append(f"- type: detector")
        lines.append(f"- detected: {detected}")
        if reason:
            lines.append(f"- reason: {reason}")
        if confidence:
            lines.append(f"- confidence: {confidence}")
        return "\n".join(lines)
    # Scoring agent.
    overall = prov.get("overall_score")
    if overall is not None:
        try:
            lines.append(f"- overall_score: {float(overall):.2f}/10")
        except (TypeError, ValueError):
            lines.append(f"- overall_score: {overall}")
    scores = prov.get("scores") or {}
    if scores:
        lines.append("- per-dimension scores:")
        for dim, val in scores.items():
            try:
                lines.append(f"  - {dim}: {float(val):.2f}/10")
            except (TypeError, ValueError):
                lines.append(f"  - {dim}: {val}")
    justifications = prov.get("justifications") or {}
    if justifications:
        lines.append("- justifications:")
        for dim, text in justifications.items():
            lines.append(f"  - {dim}: {str(text)[:300]}")
    brief = (prov.get("brief") or "").strip()
    if brief:
        lines.append(f"- brief: {brief[:500]}")
    key_strengths = prov.get("key_strengths") or []
    if key_strengths:
        lines.append("- key strengths:")
        for s in key_strengths[:10]:
            if isinstance(s, str):
                lines.append(f"  - {s[:200]}")
    red_flags = prov.get("red_flags") or []
    if red_flags:
        lines.append("- red flags:")
        for f in red_flags[:10]:
            if isinstance(f, str):
                lines.append(f"  - {f[:200]}")
            elif isinstance(f, dict):
                lines.append(f"  - {str(f.get('flag') or f)[:200]}")
    return "\n".join(lines)


def _build_judge_prompt(agent_config: dict,
                        parent_provenance: dict[str, dict]) -> str:
    """Interpolate the judge's prompt template with parent provenance +
    job context. The template itself lives in the agent yaml's
    `prompt_path` (same convention as L1 agents).

    Unlike `runner.build_agent_prompt`, the judge does NOT receive a
    candidate profile — only the specialists' findings. That's the
    whole point: the judge's input is specialist OPINIONS, not the
    raw resume. If the judge ever needs the resume, that's a sign
    the specialists aren't producing enough signal.
    """
    from src.config import GLIMPSE_CONFIGS_DIR

    prompt_path = agent_config.get("prompt_path", "")
    if not prompt_path:
        raise AggregatorRefused(
            f"llm_judge agent {agent_config.get('name', '?')!r} has "
            f"no prompt_path — cannot build prompt"
        )
    template_file = GLIMPSE_CONFIGS_DIR / prompt_path
    if not template_file.exists():
        raise AggregatorRefused(
            f"llm_judge prompt template missing: {template_file}"
        )
    template = template_file.read_text()

    # Format parents into two blocks: scoring specialists, detectors.
    # Legacy detector shells (no `detected`, no `overall_score`) are
    # silently omitted from the prompt — see `_is_legacy_detector_shell`.
    # The judge runs with whatever is actually populated.
    scoring_blocks = []
    detector_blocks = []
    for name, prov in parent_provenance.items():
        if not isinstance(prov, dict):
            continue
        if "detected" in prov:
            detector_blocks.append(_format_parent_for_judge(name, prov))
        elif _is_detector_parent_name(name) and _is_legacy_detector_shell(prov):
            continue  # silently omit — validator already accepted it
        else:
            scoring_blocks.append(_format_parent_for_judge(name, prov))
    l1_evaluations = "\n\n".join(scoring_blocks) if scoring_blocks else "(none)"
    detector_findings = "\n\n".join(detector_blocks) if detector_blocks else "(none)"

    # Interpolate. Keep the placeholder set small and documented in
    # the prompt template itself.
    prompt = template
    prompt = prompt.replace("{l1_evaluations}", l1_evaluations)
    prompt = prompt.replace("{detector_findings}", detector_findings)
    return prompt


def _parse_judge_response(response: str,
                          parent_provenance: dict[str, dict]) -> dict:
    """Extract, sanitize, and strictly validate the judge's JSON output.

    Raises `AggregatorRefused` on ANY deviation from the schema (missing
    field, out-of-range number, short synthesis, missing evidence,
    wrong axis name, unknown specialist in evidence, etc.). The
    fail-fast stance is deliberate — we never want to silently absorb
    a partial or malformed judge response into provenance.
    """
    import json as _json
    import re as _re
    from src.sanitizer import sanitize_extracted_json

    if not response or not response.strip():
        raise AggregatorRefused("judge returned empty response")

    # --- 1. Extract the JSON payload (reuses runner.py's pattern) -----
    json_str = response.strip()
    if "```json" in json_str:
        start = json_str.index("```json") + 7
        try:
            end = json_str.index("```", start)
        except ValueError:
            raise AggregatorRefused("judge response has unterminated ```json block")
        json_str = json_str[start:end].strip()
    elif "```" in json_str:
        start = json_str.index("```") + 3
        try:
            end = json_str.index("```", start)
        except ValueError:
            raise AggregatorRefused("judge response has unterminated ``` block")
        json_str = json_str[start:end].strip()
    if "{" in json_str:
        brace_start = json_str.index("{")
        depth = 0
        last_brace = brace_start
        for i in range(brace_start, len(json_str)):
            if json_str[i] == "{":
                depth += 1
            elif json_str[i] == "}":
                depth -= 1
                if depth == 0:
                    last_brace = i
                    break
        json_str = json_str[brace_start:last_brace + 1]

    try:
        data = _json.loads(json_str)
    except _json.JSONDecodeError as e:
        raise AggregatorRefused(
            f"judge response is not valid JSON: {e}. "
            f"Raw response starts with: {response[:200]!r}"
        )

    # --- 2. Type check BEFORE sanitize (sanitize replaces non-dict
    #    with {} which would then trip the missing-field check with
    #    a misleading error message).
    if not isinstance(data, dict):
        raise AggregatorRefused(
            f"judge response root is not an object (got {type(data).__name__})"
        )

    # --- 3. Sanitize (same defense L1 agents use) ---------------------
    data = sanitize_extracted_json(data, source="llm_judge")

    # --- 3. Strict schema validation ---------------------------------
    # Score fields are MANDATORY — a missing score is a real failure.
    score_fields = (
        ("fit_score", 0.0, 10.0),
        ("trust_score", 0.0, 10.0),
        ("hardworking_score", 0.0, 10.0),
        ("smart_score", 0.0, 10.0),
    )
    for field_name, lo, hi in score_fields:
        if field_name not in data:
            raise AggregatorRefused(
                f"judge response missing required field {field_name!r}"
            )
        val = data[field_name]
        try:
            v = float(val)
        except (TypeError, ValueError):
            raise AggregatorRefused(
                f"judge field {field_name!r} is not numeric ({val!r})"
            )
        if v < lo or v > hi:
            raise AggregatorRefused(
                f"judge field {field_name!r}={v} is out of range [{lo}, {hi}]"
            )
        data[field_name] = v  # normalize to float

    # Confidence fields are DEFAULTED if missing. Observed in phase 2
    # drain: Sonnet occasionally drops `hardworking_confidence` and/or
    # `smart_confidence` from the JSON (never fit/trust). Rather than
    # discarding the entire judge run, we default missing confidences
    # to 0.5 (midpoint — "we don't know") and record the defaulted
    # fields in a `_defaulted_confidences` list so the UI / operator
    # can distinguish "judge said 0.5" from "field was missing and
    # we had to fill in 0.5".
    #
    # Confidences that ARE present must still be valid numerics in [0, 1].
    confidence_fields = (
        "fit_confidence",
        "trust_confidence",
        "hardworking_confidence",
        "smart_confidence",
    )
    defaulted: list[str] = []
    for field_name in confidence_fields:
        if field_name not in data:
            data[field_name] = 0.5
            defaulted.append(field_name)
            continue
        val = data[field_name]
        try:
            v = float(val)
        except (TypeError, ValueError):
            raise AggregatorRefused(
                f"judge field {field_name!r} is not numeric ({val!r})"
            )
        if v < 0.0 or v > 1.0:
            raise AggregatorRefused(
                f"judge field {field_name!r}={v} is out of range [0, 1]"
            )
        data[field_name] = v
    if defaulted:
        data["_defaulted_confidences"] = defaulted
        logger.warning(
            "llm_judge: defaulted missing confidences to 0.5: %s",
            defaulted,
        )

    # synthesis: non-empty string >= _MIN_SYNTHESIS_CHARS
    synthesis = data.get("synthesis")
    if not isinstance(synthesis, str):
        raise AggregatorRefused(
            f"judge field 'synthesis' is not a string (got {type(synthesis).__name__})"
        )
    synthesis = synthesis.strip()
    if len(synthesis) < _MIN_SYNTHESIS_CHARS:
        raise AggregatorRefused(
            f"judge 'synthesis' too short ({len(synthesis)} chars, "
            f"minimum {_MIN_SYNTHESIS_CHARS})"
        )
    data["synthesis"] = synthesis

    # synthesis must mention at least N specialist agents by name.
    # This is the primary defense against a judge hallucinating a
    # verdict without reading the inputs.
    specialist_names = list(parent_provenance.keys())
    cited = [n for n in specialist_names if n in synthesis]
    if len(cited) < _MIN_SPECIALIST_CITATIONS:
        raise AggregatorRefused(
            f"judge 'synthesis' must cite at least "
            f"{_MIN_SPECIALIST_CITATIONS} specialist agents by name; "
            f"found {len(cited)} ({cited}). "
            f"Known specialists: {specialist_names}"
        )

    # evidence: non-empty list, each entry valid
    evidence = data.get("evidence")
    if not isinstance(evidence, list):
        raise AggregatorRefused(
            f"judge field 'evidence' is not a list (got {type(evidence).__name__})"
        )
    if not evidence:
        raise AggregatorRefused("judge 'evidence' list is empty")
    specialist_name_set = set(specialist_names)
    cleaned_evidence = []
    for i, entry in enumerate(evidence):
        if not isinstance(entry, dict):
            raise AggregatorRefused(
                f"judge evidence[{i}] is not an object"
            )
        axis = entry.get("axis")
        if axis not in _JUDGE_AXES:
            raise AggregatorRefused(
                f"judge evidence[{i}] has invalid axis {axis!r}; "
                f"must be one of {_JUDGE_AXES}"
            )
        from_agent = entry.get("from")
        if from_agent not in specialist_name_set:
            raise AggregatorRefused(
                f"judge evidence[{i}] cites unknown specialist "
                f"{from_agent!r}; known: {sorted(specialist_name_set)}"
            )
        quote = entry.get("quote")
        if not isinstance(quote, str) or not quote.strip():
            raise AggregatorRefused(
                f"judge evidence[{i}] has empty or non-string 'quote'"
            )
        cleaned_evidence.append({
            "axis": axis,
            "from": from_agent,
            "quote": quote.strip()[:200],
        })
    data["evidence"] = cleaned_evidence

    return data


def llm_judge(agent_config: dict,
              parent_provenance: dict[str, dict]) -> dict:
    """LLM-based aggregator. Reads parent provenance (including
    detector outputs), calls the judge model configured in
    `agent_config['model']`, parses + strictly validates the JSON
    response, and returns a result dict in the same shape as
    `weighted_average` plus the new `confidences`, `evidence`,
    `_cost`, and `_model` fields.

    GIGO: every declared parent is validated up front via
    `_validate_parent_for_judge` (which accepts detector parents but
    still refuses synth / null / non-numeric / non-dict entries). If
    any parent fails, `AggregatorRefused` is raised BEFORE any LLM
    call — no wasted cost on broken data.

    The judge's `fit_score` becomes the aggregator's `overall_score`
    (the headline number that flows through the existing API / scatter /
    ranking paths). The 4 axis scores land in `scores` under keys
    `fit`, `trust`, `hardworking`, `smart`. The 4 confidences land in
    a new `confidences` dict.
    """
    # 1. Validate every parent BEFORE touching the LLM.
    for name, prov in parent_provenance.items():
        _validate_parent_for_judge(name, prov)

    # 2. Build the prompt from parent provenance + the template file.
    prompt = _build_judge_prompt(agent_config, parent_provenance)

    # 3. Call the LLM. `src.llm.call` records cost/model on the
    #    function object after each call; we read them back below.
    from src.llm import call as _llm_call
    model = agent_config.get("model") or "claude-sonnet-4-20250514"
    response = _llm_call(
        prompt,
        model=model,
        max_tokens=4096,
        step="composite-llm-judge",
        candidate_id="",  # logged per-call by eval_agent.py wrapper
    )

    # 4. Parse + validate the response. Raises AggregatorRefused on
    #    any deviation from the strict schema.
    parsed = _parse_judge_response(response, parent_provenance)

    # 5. Derive tier from the fit_score via the agent yaml's tiers.
    tiers_config = agent_config.get("tiers") or {}
    tier = _tier_for_score(parsed["fit_score"], tiers_config)

    # 6. Assemble the result dict. Shape matches weighted_average for
    #    the fields the existing read paths consume (overall_score,
    #    scores, tier, brief). The new fields (confidences, evidence,
    #    _cost, _model) are additive — weighted_average returns neither.
    result = {
        "overall_score": parsed["fit_score"],
        "scores": {
            "fit":         parsed["fit_score"],
            "trust":       parsed["trust_score"],
            "hardworking": parsed["hardworking_score"],
            "smart":       parsed["smart_score"],
        },
        "tier": tier,
        "brief": parsed["synthesis"],
        "confidences": {
            "fit":         parsed["fit_confidence"],
            "trust":       parsed["trust_confidence"],
            "hardworking": parsed["hardworking_confidence"],
            "smart":       parsed["smart_confidence"],
        },
        "evidence": parsed["evidence"],
        "_cost":  float(getattr(_llm_call, "last_cost", 0.0) or 0.0),
        "_model": str(getattr(_llm_call, "last_model", model) or model),
    }
    # If the parser had to fill in missing confidence fields, surface
    # the list so the UI / operator can distinguish "judge said 0.5"
    # from "judge omitted this field and we defaulted".
    if parsed.get("_defaulted_confidences"):
        result["_defaulted_confidences"] = parsed["_defaulted_confidences"]
    return result


# ---- registry --------------------------------------------------------------

AGGREGATORS = {
    "weighted_average": weighted_average,
    "llm_judge": llm_judge,
}


def run_aggregator(agent_config: dict,
                   parent_provenance: dict[str, dict]) -> dict:
    """Dispatch to the aggregation function named by `agent.aggregation`.

    Raises `ValueError` if the function is unknown — fail loudly so a
    typo in the agent yaml doesn't silently produce empty results.
    """
    method = agent_config.get("aggregation", "weighted_average")
    fn = AGGREGATORS.get(method)
    if fn is None:
        raise ValueError(
            f"Unknown aggregator method {method!r}. "
            f"Known methods: {sorted(AGGREGATORS)}"
        )
    return fn(agent_config, parent_provenance)
