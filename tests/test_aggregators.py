"""Tests for `src/aggregators.py` (plan 18 P9 / Q19 / R7).

Aggregators are agents with `type: aggregator` that compute a derived
score from their parents' provenance. They never call the LLM — they're
pure functions, fully testable without mocking.
"""

from __future__ import annotations

import pytest

from src.aggregators import (
    weighted_average,
    run_aggregator,
    _tier_for_score,
    _validate_parent,
    _is_synth_shape,
    AggregatorRefused,
)


# ---- tier mapping ---------------------------------------------------------

TIERS = {
    "top":            {"min_score": 8.0},
    "above_average":  {"min_score": 6.5},
    "average":        {"min_score": 4.5},
    "below_average":  {"min_score": 2.5},
    "flagged":        {"min_score": 0.0},
}


def test_tier_for_score_top():
    assert _tier_for_score(9.0, TIERS) == "top"


def test_tier_for_score_above_average():
    assert _tier_for_score(7.0, TIERS) == "above_average"


def test_tier_for_score_average():
    assert _tier_for_score(5.0, TIERS) == "average"


def test_tier_for_score_below_average():
    assert _tier_for_score(3.0, TIERS) == "below_average"


def test_tier_for_score_flagged():
    assert _tier_for_score(1.0, TIERS) == "flagged"


def test_tier_for_score_at_boundary_top():
    assert _tier_for_score(8.0, TIERS) == "top"


def test_tier_for_score_at_boundary_above_avg():
    assert _tier_for_score(6.5, TIERS) == "above_average"


def test_tier_for_score_zero():
    assert _tier_for_score(0.0, TIERS) == "flagged"


def test_tier_for_score_no_config():
    assert _tier_for_score(5.0, {}) == ""


def test_tier_for_score_unsorted_config():
    """Config tiers can be in any order; the function sorts internally."""
    unsorted = {
        "average":     {"min_score": 4.5},
        "top":         {"min_score": 8.0},
        "flagged":     {"min_score": 0.0},
    }
    assert _tier_for_score(9.0, unsorted) == "top"
    assert _tier_for_score(5.0, unsorted) == "average"
    assert _tier_for_score(0.5, unsorted) == "flagged"


# ---- weighted_average -----------------------------------------------------


CFG_WEIGHTED = {
    "name": "composite-weighted-mean",
    "type": "aggregator",
    "aggregation": "weighted_average",
    "weights": {
        "advocate-work-history": 0.3,
        "advocate-education": 0.15,
        "advocate-projects": 0.25,
        "screener-quality": 0.15,
        "screener-fit": 0.15,
    },
    "tiers": TIERS,
}


def _prov(overall_score: float | None) -> dict:
    return {"overall_score": overall_score, "scores": {"dim1": overall_score or 0}}


def test_weighted_average_simple():
    parents = {
        "advocate-work-history": _prov(8.0),
        "advocate-education":    _prov(7.0),
        "advocate-projects":     _prov(7.5),
        "screener-quality":      _prov(6.0),
        "screener-fit":          _prov(7.0),
    }
    result = weighted_average(CFG_WEIGHTED, parents)
    # 8.0*0.3 + 7.0*0.15 + 7.5*0.25 + 6.0*0.15 + 7.0*0.15 = 7.275
    assert result["overall_score"] == 7.27 or result["overall_score"] == 7.28
    assert result["tier"] == "above_average"


def test_weighted_average_returns_breakdowns():
    parents = {
        "advocate-work-history": _prov(8.0),
        "screener-fit":          _prov(7.0),
    }
    result = weighted_average(CFG_WEIGHTED, parents)
    assert result["scores"]["advocate-work-history"] == 8.0
    assert result["scores"]["screener-fit"] == 7.0


def test_weighted_average_refuses_null_score_parent():
    """Plan-18 GIGO: a single null-scored parent makes the aggregator
    refuse — no partial average. The earlier "skip silently" behavior
    is gone because it produced confidently wrong numbers when the
    operator thought every parent had contributed."""
    parents = {
        "advocate-work-history": _prov(8.0),
        "advocate-projects":     _prov(None),  # null score
        "screener-fit":          _prov(7.0),
    }
    with pytest.raises(AggregatorRefused, match="advocate-projects.*overall_score is None"):
        weighted_average(CFG_WEIGHTED, parents)


def test_weighted_average_refuses_when_all_parents_null():
    parents = {
        "advocate-work-history": _prov(None),
        "screener-fit":          _prov(None),
    }
    with pytest.raises(AggregatorRefused, match="overall_score is None"):
        weighted_average(CFG_WEIGHTED, parents)


def test_weighted_average_unweighted_parent_uses_default():
    """A parent with no weight in the config gets default 0.1.

    (Pre-GIGO behavior preserved — this is a config-time concern,
    not data garbage. Worth flagging in a separate followup if we
    want to require explicit weights.)"""
    cfg = {**CFG_WEIGHTED, "weights": {"advocate-work-history": 0.5}}
    parents = {
        "advocate-work-history": _prov(8.0),  # weight 0.5
        "advocate-education":    _prov(6.0),  # default weight 0.1
    }
    result = weighted_average(cfg, parents)
    # (8*0.5 + 6*0.1) / 0.6 = 7.67
    expected = round((8.0 * 0.5 + 6.0 * 0.1) / (0.5 + 0.1), 2)
    assert result["overall_score"] == expected


def test_weighted_average_refuses_non_dict_provenance():
    """A garbage non-dict parent makes the aggregator refuse rather
    than silently skip it."""
    parents = {
        "advocate-work-history": _prov(8.0),
        "garbage":               "not a dict",
        "screener-fit":          _prov(7.0),
    }
    with pytest.raises(AggregatorRefused, match="garbage.*missing or empty"):
        weighted_average(CFG_WEIGHTED, parents)


def test_weighted_average_refuses_empty_dict_parent():
    """A parent present in the dict but with `{}` as the value (the
    shape eval_agent.py builds when a dep has no provenance entry)
    is treated as missing — refuse."""
    parents = {
        "advocate-work-history": _prov(8.0),
        "advocate-projects":     {},
        "screener-fit":          _prov(7.0),
    }
    with pytest.raises(AggregatorRefused, match="advocate-projects.*missing or empty"):
        weighted_average(CFG_WEIGHTED, parents)


def test_weighted_average_refuses_non_numeric_overall():
    parents = {
        "advocate-work-history": {"overall_score": "high", "scores": {"d": 7.0}},
        "screener-fit":          _prov(7.0),
    }
    with pytest.raises(AggregatorRefused, match="not numeric"):
        weighted_average(CFG_WEIGHTED, parents)


# ---- GIGO: synth-shape detection ------------------------------------------


def test_weighted_average_refuses_all_zero_synth():
    """The exact shape of the 2 leaked candidates: overall=0.0 with
    all-0.0 scoring dimensions. Real LLM output never produces uniform
    zero — refuse rather than absorb the garbage."""
    bad = {"overall_score": 0.0, "scores": {"a": 0.0, "b": 0.0, "c": 0.0}}
    parents = {
        "advocate-work-history": _prov(8.0),
        "screener-quality":      bad,
        "screener-fit":          _prov(7.0),
    }
    with pytest.raises(AggregatorRefused, match="screener-quality.*all scoring dimensions are exactly 0.0"):
        weighted_average(CFG_WEIGHTED, parents)


def test_weighted_average_refuses_all_five_synth():
    """The S1 lenient-validator default-fill: all dimensions exactly 5.0."""
    bad = {"overall_score": 5.0, "scores": {"a": 5.0, "b": 5.0}}
    parents = {
        "advocate-work-history": _prov(8.0),
        "advocate-education":    bad,
        "screener-fit":          _prov(7.0),
    }
    with pytest.raises(AggregatorRefused, match="advocate-education.*all scoring dimensions are exactly 5.0"):
        weighted_average(CFG_WEIGHTED, parents)


def test_weighted_average_refuses_empty_scores_synth():
    """The S6/S7/S8 screen.py fallback: overall_score=5.0 with empty scores."""
    bad = {"overall_score": 5.0, "scores": {}}
    parents = {
        "advocate-work-history": _prov(8.0),
        "screener-fit":          bad,
    }
    with pytest.raises(AggregatorRefused, match="screener-fit.*scores dict is empty"):
        weighted_average(CFG_WEIGHTED, parents)


def test_weighted_average_refuses_missing_scores_key():
    """A prov entry with overall_score but no `scores` field at all
    (suggesting partial write or non-validator-enforced data) is also
    synth-shaped."""
    bad = {"overall_score": 7.0}  # no scores key
    parents = {
        "advocate-work-history": _prov(8.0),
        "screener-fit":          bad,
    }
    with pytest.raises(AggregatorRefused, match="screener-fit.*scores dict missing"):
        weighted_average(CFG_WEIGHTED, parents)


def test_weighted_average_refuses_detector_parent():
    """An aggregator that lists a detector-type agent in `deps:` is a
    config error — detectors don't have an overall_score and the
    aggregator can't sensibly average a boolean. Fail loudly so the
    crew yaml gets fixed."""
    detector = {"detected": True, "config_hash": "abc"}
    parents = {
        "advocate-work-history": _prov(8.0),
        "detector-intern":       detector,
    }
    with pytest.raises(AggregatorRefused, match="detector-intern.*detector-type parents are not"):
        weighted_average(CFG_WEIGHTED, parents)


def test_weighted_average_refuses_when_no_positive_weight():
    """Edge case: weights config zeros out every dep. The aggregator
    can't divide by zero, so refuse with a config-error message."""
    cfg = {
        "weights": {"advocate-work-history": 0, "screener-fit": 0},
        "tiers": TIERS,
    }
    parents = {
        "advocate-work-history": _prov(8.0),
        "screener-fit":          _prov(7.0),
    }
    with pytest.raises(AggregatorRefused, match="no parent has positive weight"):
        weighted_average(cfg, parents)


# ---- _validate_parent unit tests ------------------------------------------


def test_validate_parent_accepts_real_data():
    _validate_parent("a", {"overall_score": 7.5, "scores": {"d": 7.5}})  # no raise


def test_validate_parent_rejects_none():
    with pytest.raises(AggregatorRefused, match="missing or empty"):
        _validate_parent("a", None)


def test_validate_parent_rejects_non_dict():
    with pytest.raises(AggregatorRefused, match="missing or empty"):
        _validate_parent("a", "not a dict")


def test_validate_parent_rejects_empty_dict():
    with pytest.raises(AggregatorRefused, match="missing or empty"):
        _validate_parent("a", {})


def test_validate_parent_rejects_null_overall():
    with pytest.raises(AggregatorRefused, match="overall_score is None"):
        _validate_parent("a", {"overall_score": None, "scores": {"d": 7.0}})


def test_validate_parent_rejects_string_overall():
    with pytest.raises(AggregatorRefused, match="not numeric"):
        _validate_parent("a", {"overall_score": "high", "scores": {"d": 7.0}})


def test_validate_parent_rejects_detector():
    with pytest.raises(AggregatorRefused, match="detector-type parents"):
        _validate_parent("a", {"detected": False, "config_hash": "x"})


def test_validate_parent_rejects_all_zero_scores():
    with pytest.raises(AggregatorRefused, match="all scoring dimensions are exactly 0.0"):
        _validate_parent("a", {"overall_score": 0.0, "scores": {"x": 0.0, "y": 0.0}})


def test_validate_parent_rejects_all_five_scores():
    with pytest.raises(AggregatorRefused, match="all scoring dimensions are exactly 5.0"):
        _validate_parent("a", {"overall_score": 5.0, "scores": {"x": 5.0, "y": 5.0}})


def test_validate_parent_rejects_empty_scores_dict():
    with pytest.raises(AggregatorRefused, match="scores dict is empty"):
        _validate_parent("a", {"overall_score": 5.0, "scores": {}})


def test_validate_parent_rejects_missing_scores():
    with pytest.raises(AggregatorRefused, match="scores dict missing"):
        _validate_parent("a", {"overall_score": 5.0})


def test_validate_parent_rejects_non_dict_scores():
    with pytest.raises(AggregatorRefused, match="scores is .*, not dict"):
        _validate_parent("a", {"overall_score": 5.0, "scores": "garbage"})


def test_is_synth_shape_real_data_passes():
    is_synth, reason = _is_synth_shape({"a": 7.5, "b": 8.0, "c": 6.0}, 7.2)
    assert is_synth is False
    assert reason == ""


def test_is_synth_shape_mixed_zero_and_real():
    """A scoring agent that has SOME zero dimensions but not all is
    legitimate (e.g. zero domain_relevance for a totally off-topic
    candidate). Don't flag as synth."""
    is_synth, reason = _is_synth_shape({"a": 0.0, "b": 7.5, "c": 8.0}, 5.2)
    assert is_synth is False


def test_weighted_average_brief_is_auditable():
    """The brief should let an operator verify the math without
    spelunking through state.yaml. List every parent's contribution
    and weight."""
    parents = {
        "advocate-work-history": _prov(8.0),
        "screener-fit":          _prov(7.0),
    }
    result = weighted_average(CFG_WEIGHTED, parents)
    brief = result["brief"]
    assert "advocate-work-history" in brief
    assert "screener-fit" in brief
    assert "8.00" in brief  # WH score
    assert "7.00" in brief  # SF score
    assert "0.30" in brief  # WH weight
    assert "0.15" in brief  # SF weight


# ---- registry / run_aggregator dispatch -----------------------------------


def test_run_aggregator_dispatches_weighted_average():
    parents = {"a": _prov(7.0), "b": _prov(8.0)}
    result = run_aggregator(
        {"aggregation": "weighted_average", "weights": {"a": 1.0, "b": 1.0}},
        parents,
    )
    assert result["overall_score"] == 7.5  # (7+8)/2


def test_run_aggregator_default_method():
    """If `aggregation` is missing, defaults to weighted_average."""
    parents = {"a": _prov(7.0), "b": _prov(8.0)}
    result = run_aggregator({"weights": {"a": 1.0, "b": 1.0}}, parents)
    assert result["overall_score"] == 7.5


def test_run_aggregator_unknown_method_raises():
    with pytest.raises(ValueError, match="Unknown aggregator method"):
        run_aggregator({"aggregation": "magic_eight_ball"}, {})


# ============================================================================
# llm_judge (plan 19) — LLM-based synthesis aggregator
# ============================================================================
#
# The judge reads the FULL parent provenance (per-dimension scores,
# briefs, key strengths, red flags, detector outputs) and calls an LLM
# to produce a 4-axis judgment with per-axis confidence. Tests here
# exercise: (a) parent validation (GIGO loosened to accept detectors),
# (b) the JSON response parser + strict schema validation, and
# (c) end-to-end flow with the LLM call mocked via monkeypatch.


import json as _json

from src.aggregators import (
    llm_judge,
    _validate_parent_for_judge,
    _parse_judge_response,
    _format_parent_for_judge,
)


CFG_JUDGE = {
    "name": "composite-llm-judge",
    "type": "aggregator",
    "aggregation": "llm_judge",
    "model": "claude-sonnet-4-20250514",
    "prompt_path": "agents/composite-llm-judge.prompt.md",
    "version": "1.0",
    "tiers": TIERS,
}


# ---- fixtures -------------------------------------------------------------


def _valid_scoring_parent(overall: float = 7.5) -> dict:
    """A valid non-synth scoring parent provenance entry."""
    return {
        "overall_score": overall,
        "scores": {
            "skills_match":     overall,
            "experience_level": overall - 0.5,
            "domain_relevance": overall + 0.2,
        },
        "brief": (
            f"Candidate shows solid signals with an overall of {overall}. "
            f"Strong in applied skills and recent trajectory."
        ),
        "key_strengths": ["consistent delivery", "clear ownership"],
        "red_flags": [],
        "config_hash": "abc12345",
    }


def _valid_detector_parent(detected: bool = False) -> dict:
    return {
        "detected": detected,
        "reason": "no intern signals in title/company",
        "config_hash": "detxxxxx",
    }


def _valid_judge_parents() -> dict:
    """Full set of 5 scoring specialists + 1 detector — the v2-default
    crew's exact deps list for composite-llm-judge."""
    return {
        "advocate-education":    _valid_scoring_parent(7.0),
        "advocate-projects":     _valid_scoring_parent(8.2),
        "advocate-work-history": _valid_scoring_parent(7.5),
        "screener-fit":          _valid_scoring_parent(6.8),
        "screener-quality":      _valid_scoring_parent(7.8),
        "detector-intern":       _valid_detector_parent(detected=False),
    }


def _valid_judge_json(parents: dict) -> str:
    """A valid judge response. Cites 2 specialists by name in the
    synthesis to satisfy the citation requirement, uses only parent
    names that actually appear in `parents`."""
    names = [n for n in parents.keys() if "detector" not in n]
    synth = (
        f"The candidate looks strong overall. {names[0]} highlighted "
        f"clear project ownership and consistent delivery across recent "
        f"roles, with evidence of stepping up to larger scopes. "
        f"{names[1]} agreed the trajectory is above average and noted "
        f"the depth of technical signals. The specialists converge on "
        f"a solid hire — no significant red flags. The main uncertainty "
        f"is whether the depth extends beyond the visible projects, "
        f"which tempers the smart-axis confidence slightly."
    )
    return _json.dumps({
        "fit_score": 7.6,
        "fit_confidence": 0.82,
        "trust_score": 8.1,
        "trust_confidence": 0.88,
        "hardworking_score": 7.5,
        "hardworking_confidence": 0.75,
        "smart_score": 7.0,
        "smart_confidence": 0.62,
        "synthesis": synth,
        "evidence": [
            {"axis": "fit",         "from": names[0], "quote": "clear project ownership"},
            {"axis": "trust",       "from": names[1], "quote": "consistent delivery"},
            {"axis": "hardworking", "from": names[0], "quote": "stepping up to larger scopes"},
        ],
    })


def _patch_llm_call(monkeypatch, response: str, *,
                    last_cost: float = 0.023,
                    last_model: str = "claude-sonnet-4-20250514"):
    """Replace `src.llm.call` with a stub that returns `response` and
    sets the usual `last_cost` / `last_model` attributes the judge
    reads back off the function object."""
    def _stub(prompt, *args, **kwargs):
        _stub.last_prompt = prompt
        return response
    _stub.last_cost = last_cost
    _stub.last_model = last_model
    import src.llm as _llm_mod
    monkeypatch.setattr(_llm_mod, "call", _stub)
    return _stub


# ---- _validate_parent_for_judge: loosened GIGO ---------------------------


def test_judge_validator_accepts_valid_scoring_parent():
    _validate_parent_for_judge("advocate-projects", _valid_scoring_parent())


def test_judge_validator_accepts_detector_true():
    _validate_parent_for_judge("detector-intern", _valid_detector_parent(True))


def test_judge_validator_accepts_detector_false():
    _validate_parent_for_judge("detector-intern", _valid_detector_parent(False))


def test_judge_validator_rejects_detector_non_bool():
    with pytest.raises(AggregatorRefused, match="non-boolean"):
        _validate_parent_for_judge("detector-intern", {"detected": "maybe"})


def test_judge_validator_rejects_detector_none():
    with pytest.raises(AggregatorRefused, match="non-boolean"):
        _validate_parent_for_judge("detector-intern", {"detected": None})


def test_judge_validator_rejects_missing_parent():
    with pytest.raises(AggregatorRefused, match="missing or empty"):
        _validate_parent_for_judge("advocate-projects", None)


def test_judge_validator_rejects_non_dict_parent():
    with pytest.raises(AggregatorRefused, match="missing or empty"):
        _validate_parent_for_judge("advocate-projects", "garbage")


def test_judge_validator_rejects_empty_dict_parent():
    with pytest.raises(AggregatorRefused, match="missing or empty"):
        _validate_parent_for_judge("advocate-projects", {})


def test_judge_validator_rejects_null_overall():
    with pytest.raises(AggregatorRefused, match="overall_score is None"):
        _validate_parent_for_judge(
            "advocate-projects",
            {"overall_score": None, "scores": {"a": 7.0}},
        )


def test_judge_validator_rejects_non_numeric_overall():
    with pytest.raises(AggregatorRefused, match="not numeric"):
        _validate_parent_for_judge(
            "advocate-projects",
            {"overall_score": "high", "scores": {"a": 7.0}},
        )


def test_judge_validator_rejects_all_zero_synth():
    with pytest.raises(AggregatorRefused, match="synth-shaped"):
        _validate_parent_for_judge(
            "advocate-projects",
            {"overall_score": 0.0, "scores": {"a": 0.0, "b": 0.0}},
        )


def test_judge_validator_rejects_all_five_synth():
    with pytest.raises(AggregatorRefused, match="synth-shaped"):
        _validate_parent_for_judge(
            "advocate-projects",
            {"overall_score": 5.0, "scores": {"a": 5.0, "b": 5.0}},
        )


def test_judge_validator_rejects_empty_scores_synth():
    with pytest.raises(AggregatorRefused, match="synth-shaped"):
        _validate_parent_for_judge(
            "advocate-projects",
            {"overall_score": 5.0, "scores": {}},
        )


def test_judge_validator_rejects_missing_scores_synth():
    with pytest.raises(AggregatorRefused, match="synth-shaped"):
        _validate_parent_for_judge(
            "advocate-projects",
            {"overall_score": 5.0},
        )


# ---- Legacy detector shells (phase 2 hotfix) ---------------------------
#
# Older candidates have a placeholder `detector-intern` provenance entry
# with only metadata (config_hash, config_path, output_path, etc.) and
# no `detected` key, no `overall_score`. The detector framework was added
# later; these shells are transient and the detector worker will
# eventually repopulate them. The judge should treat them as "detector
# absent" rather than "broken data", because (a) refusing would block
# the judge from running on legacy candidates, and (b) writing an
# `ok: false` entry would poison the candidate's health check and
# prevent it from being re-judged after the detector runs.


def test_judge_validator_accepts_legacy_detector_shell():
    """The exact shape seen on older candidates: detector-intern entry
    with only config_hash + metadata, no `detected`, no `overall_score`."""
    shell = {
        "config_hash": "40d6b76e",
        "config_path": "glimpse-config/agents/detector-intern.yaml",
        "output_path": "evaluations/v2-default/detector-intern_40d6b76e.yaml",
        "model": "unknown",
        "blind": True,
        "at": "",
    }
    _validate_parent_for_judge("detector-intern", shell)  # no raise


def test_judge_validator_accepts_any_detector_prefixed_shell():
    """The convention is that any agent named `detector-*` is a
    detector, so a legacy shell for a hypothetical `detector-foo`
    is treated the same way."""
    shell = {"config_hash": "abc", "model": "unknown"}
    _validate_parent_for_judge("detector-foo", shell)  # no raise


def test_judge_validator_rejects_legacy_shell_for_scoring_agent():
    """A legacy shell (no detected, no overall_score) on an agent whose
    name does NOT start with `detector-` is still treated as a broken
    scoring parent and refused."""
    shell = {
        "config_hash": "abc",
        "config_path": "glimpse-config/agents/advocate-projects.yaml",
    }
    with pytest.raises(AggregatorRefused, match="overall_score is None"):
        _validate_parent_for_judge("advocate-projects", shell)


def test_llm_judge_skips_legacy_detector_shell_in_prompt(monkeypatch, tmp_path):
    """End-to-end: a legacy detector shell in the parent dict should
    not cause refusal AND should not appear in the prompt's detector
    section. The judge runs on the 5 scoring specialists alone."""
    fake_template = tmp_path / "j.md"
    fake_template.write_text(
        "Specialists:\n{l1_evaluations}\n\nDetectors:\n{detector_findings}"
    )
    cfg = {**CFG_JUDGE, "prompt_path": "j.md"}
    import src.config as _cfg_mod
    monkeypatch.setattr(_cfg_mod, "GLIMPSE_CONFIGS_DIR", tmp_path)

    parents = _valid_judge_parents()
    # Replace the detector with a legacy shell
    parents["detector-intern"] = {
        "config_hash": "40d6b76e",
        "model": "unknown",
        "at": "",
    }
    _patch_llm_call(monkeypatch, _valid_judge_json(parents))

    # Should not raise — the shell is recognized as transient
    result = llm_judge(cfg, parents)
    assert result["overall_score"] == 7.6

    # Capture the prompt the LLM would have seen. Re-fetch the stub.
    import src.llm as _llm_mod
    stub = _llm_mod.call
    prompt = getattr(stub, "last_prompt", "")
    # The detector findings block should be "(none)" because the only
    # detector parent was a legacy shell
    assert "Detectors:\n(none)" in prompt
    # The scoring specialists should all still appear
    assert "advocate-projects" in prompt
    assert "screener-fit" in prompt



# ---- _parse_judge_response: strict schema validation -------------------


def test_parser_accepts_valid_response():
    parents = _valid_judge_parents()
    parsed = _parse_judge_response(_valid_judge_json(parents), parents)
    assert parsed["fit_score"] == 7.6
    assert parsed["fit_confidence"] == 0.82
    assert len(parsed["evidence"]) == 3


def test_parser_strips_markdown_json_fences():
    parents = _valid_judge_parents()
    raw = "```json\n" + _valid_judge_json(parents) + "\n```"
    parsed = _parse_judge_response(raw, parents)
    assert parsed["fit_score"] == 7.6


def test_parser_strips_plain_markdown_fences():
    parents = _valid_judge_parents()
    raw = "```\n" + _valid_judge_json(parents) + "\n```"
    parsed = _parse_judge_response(raw, parents)
    assert parsed["fit_score"] == 7.6


def test_parser_rejects_empty_response():
    with pytest.raises(AggregatorRefused, match="empty"):
        _parse_judge_response("", _valid_judge_parents())


def test_parser_rejects_unparseable_json():
    with pytest.raises(AggregatorRefused, match="not valid JSON"):
        _parse_judge_response("this is not JSON", _valid_judge_parents())


def test_parser_rejects_non_object_root():
    with pytest.raises(AggregatorRefused, match="not valid JSON|not an object"):
        _parse_judge_response("[1, 2, 3]", _valid_judge_parents())


def _mutate_valid_response(parents: dict, **overrides) -> str:
    """Parse the default valid response, merge overrides, re-serialize.
    Use pop_<field> in overrides to delete a field."""
    data = _json.loads(_valid_judge_json(parents))
    for k, v in overrides.items():
        if k.startswith("pop_"):
            data.pop(k[4:], None)
        else:
            data[k] = v
    return _json.dumps(data)


def test_parser_rejects_missing_fit_score():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, pop_fit_score=True)
    with pytest.raises(AggregatorRefused, match="fit_score"):
        _parse_judge_response(raw, parents)


def test_parser_defaults_missing_fit_confidence():
    """Phase 2 hotfix: Sonnet occasionally drops confidence fields
    from the JSON. Rather than rejecting the entire judge run, the
    parser defaults missing confidences to 0.5 and records them in
    `_defaulted_confidences` so the operator can distinguish
    defaulted from real 0.5 values. This relax is ONLY for
    confidence fields — missing score fields still raise."""
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, pop_fit_confidence=True)
    parsed = _parse_judge_response(raw, parents)
    assert parsed["fit_confidence"] == 0.5
    assert "fit_confidence" in parsed.get("_defaulted_confidences", [])


def test_parser_defaults_missing_hardworking_confidence():
    """The most common failure mode from phase 2 drain: Sonnet drops
    the hardworking_confidence field."""
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, pop_hardworking_confidence=True)
    parsed = _parse_judge_response(raw, parents)
    assert parsed["hardworking_confidence"] == 0.5
    assert "hardworking_confidence" in parsed.get("_defaulted_confidences", [])


def test_parser_defaults_multiple_missing_confidences():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(
        parents,
        pop_hardworking_confidence=True,
        pop_smart_confidence=True,
    )
    parsed = _parse_judge_response(raw, parents)
    assert parsed["hardworking_confidence"] == 0.5
    assert parsed["smart_confidence"] == 0.5
    defaulted = parsed.get("_defaulted_confidences", [])
    assert "hardworking_confidence" in defaulted
    assert "smart_confidence" in defaulted


def test_parser_still_raises_missing_score_field():
    """Missing a SCORE field (fit/trust/hardworking/smart) is still
    a hard failure — only confidence fields get the default treatment."""
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, pop_hardworking_score=True)
    with pytest.raises(AggregatorRefused, match="hardworking_score"):
        _parse_judge_response(raw, parents)


def test_parser_still_raises_non_numeric_confidence():
    """A present-but-invalid confidence value still raises."""
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, fit_confidence="very high")
    with pytest.raises(AggregatorRefused, match="not numeric"):
        _parse_judge_response(raw, parents)


def test_parser_rejects_fit_score_out_of_range_high():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, fit_score=11.5)
    with pytest.raises(AggregatorRefused, match="fit_score.*out of range"):
        _parse_judge_response(raw, parents)


def test_parser_rejects_fit_score_out_of_range_low():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, fit_score=-0.5)
    with pytest.raises(AggregatorRefused, match="fit_score.*out of range"):
        _parse_judge_response(raw, parents)


def test_parser_rejects_confidence_above_one():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, trust_confidence=1.5)
    with pytest.raises(AggregatorRefused, match="trust_confidence.*out of range"):
        _parse_judge_response(raw, parents)


def test_parser_rejects_confidence_below_zero():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, smart_confidence=-0.1)
    with pytest.raises(AggregatorRefused, match="smart_confidence.*out of range"):
        _parse_judge_response(raw, parents)


def test_parser_rejects_non_numeric_score():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, hardworking_score="high")
    with pytest.raises(AggregatorRefused, match="not numeric"):
        _parse_judge_response(raw, parents)


def test_parser_rejects_short_synthesis():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, synthesis="too short")
    with pytest.raises(AggregatorRefused, match="too short"):
        _parse_judge_response(raw, parents)


def test_parser_rejects_synthesis_without_specialist_citations():
    parents = _valid_judge_parents()
    # Long synthesis but mentions no specialist by name
    bland = (
        "The candidate looks solid based on the available evidence. "
        "Multiple dimensions are strong and the overall picture is "
        "positive. There are no red flags of note. The trajectory is "
        "upward and the signals are consistent. On balance this is "
        "an above-average candidate to consider further."
    )
    assert len(bland) >= 200  # meets length
    raw = _mutate_valid_response(parents, synthesis=bland)
    with pytest.raises(AggregatorRefused, match="cite at least"):
        _parse_judge_response(raw, parents)


def test_parser_rejects_empty_evidence_list():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, evidence=[])
    with pytest.raises(AggregatorRefused, match="evidence.*empty"):
        _parse_judge_response(raw, parents)


def test_parser_rejects_evidence_with_bad_axis():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, evidence=[
        {"axis": "charisma", "from": "advocate-projects", "quote": "x"},
    ])
    with pytest.raises(AggregatorRefused, match="invalid axis"):
        _parse_judge_response(raw, parents)


def test_parser_rejects_evidence_citing_unknown_specialist():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, evidence=[
        {"axis": "fit", "from": "ghost-agent", "quote": "x"},
    ])
    with pytest.raises(AggregatorRefused, match="unknown specialist"):
        _parse_judge_response(raw, parents)


def test_parser_rejects_evidence_with_empty_quote():
    parents = _valid_judge_parents()
    raw = _mutate_valid_response(parents, evidence=[
        {"axis": "fit", "from": "advocate-projects", "quote": "   "},
    ])
    with pytest.raises(AggregatorRefused, match="empty.*quote"):
        _parse_judge_response(raw, parents)


def test_parser_truncates_long_quotes():
    parents = _valid_judge_parents()
    long_quote = "x" * 500
    raw = _mutate_valid_response(parents, evidence=[
        {"axis": "fit", "from": "advocate-projects", "quote": long_quote},
    ])
    parsed = _parse_judge_response(raw, parents)
    assert len(parsed["evidence"][0]["quote"]) <= 200


# ---- llm_judge end-to-end (LLM mocked) ----------------------------------


def test_llm_judge_happy_path(monkeypatch, tmp_path):
    """Full end-to-end with a valid LLM response. Verifies the result
    dict has the correct shape including the new fields."""
    # Stub the prompt template on disk so _build_judge_prompt works
    # without touching glimpse-config.
    fake_template = tmp_path / "judge.prompt.md"
    fake_template.write_text(
        "You are a judge. Specialists: {l1_evaluations}. "
        "Detectors: {detector_findings}."
    )
    cfg = {**CFG_JUDGE, "prompt_path": "judge.prompt.md"}
    import src.config as _cfg_mod
    monkeypatch.setattr(_cfg_mod, "GLIMPSE_CONFIGS_DIR", tmp_path)

    parents = _valid_judge_parents()
    _patch_llm_call(monkeypatch, _valid_judge_json(parents))

    result = llm_judge(cfg, parents)

    # Core shape (matches weighted_average)
    assert result["overall_score"] == 7.6
    assert result["tier"] == "above_average"
    assert result["scores"] == {
        "fit": 7.6,
        "trust": 8.1,
        "hardworking": 7.5,
        "smart": 7.0,
    }
    assert isinstance(result["brief"], str) and len(result["brief"]) >= 200

    # New fields unique to the judge
    assert result["confidences"] == {
        "fit": 0.82,
        "trust": 0.88,
        "hardworking": 0.75,
        "smart": 0.62,
    }
    assert len(result["evidence"]) == 3
    assert result["_cost"] == 0.023
    assert result["_model"] == "claude-sonnet-4-20250514"


def test_llm_judge_refuses_before_llm_call_on_bad_parent(monkeypatch, tmp_path):
    """GIGO runs BEFORE the LLM call — a synth parent means no LLM
    dollars are spent."""
    cfg = {**CFG_JUDGE}
    parents = _valid_judge_parents()
    # Inject a synth parent
    parents["advocate-projects"] = {
        "overall_score": 0.0,
        "scores": {"a": 0.0, "b": 0.0, "c": 0.0},
    }
    # Stub the LLM — we'll assert it's never called.
    called = {"count": 0}

    def _stub(*args, **kwargs):
        called["count"] += 1
        return _valid_judge_json(parents)
    _stub.last_cost = 0.0
    _stub.last_model = "unused"
    import src.llm as _llm_mod
    monkeypatch.setattr(_llm_mod, "call", _stub)

    with pytest.raises(AggregatorRefused, match="synth-shaped"):
        llm_judge(cfg, parents)
    assert called["count"] == 0, "LLM must NOT be called when parents are bad"


def test_llm_judge_accepts_detector_parent(monkeypatch, tmp_path):
    """The detector-intern parent must NOT block the judge (unlike
    weighted_average which refuses detector parents)."""
    fake_template = tmp_path / "j.md"
    fake_template.write_text("{l1_evaluations} {detector_findings}")
    cfg = {**CFG_JUDGE, "prompt_path": "j.md"}
    import src.config as _cfg_mod
    monkeypatch.setattr(_cfg_mod, "GLIMPSE_CONFIGS_DIR", tmp_path)

    parents = _valid_judge_parents()  # already includes detector-intern
    _patch_llm_call(monkeypatch, _valid_judge_json(parents))

    result = llm_judge(cfg, parents)
    assert result["overall_score"] == 7.6


def test_llm_judge_refuses_unparseable_llm_response(monkeypatch, tmp_path):
    fake_template = tmp_path / "j.md"
    fake_template.write_text("{l1_evaluations}")
    cfg = {**CFG_JUDGE, "prompt_path": "j.md"}
    import src.config as _cfg_mod
    monkeypatch.setattr(_cfg_mod, "GLIMPSE_CONFIGS_DIR", tmp_path)
    _patch_llm_call(monkeypatch, "not json at all")

    with pytest.raises(AggregatorRefused, match="not valid JSON"):
        llm_judge(cfg, _valid_judge_parents())


def test_llm_judge_refuses_incomplete_llm_response(monkeypatch, tmp_path):
    fake_template = tmp_path / "j.md"
    fake_template.write_text("{l1_evaluations}")
    cfg = {**CFG_JUDGE, "prompt_path": "j.md"}
    import src.config as _cfg_mod
    monkeypatch.setattr(_cfg_mod, "GLIMPSE_CONFIGS_DIR", tmp_path)

    parents = _valid_judge_parents()
    partial = _mutate_valid_response(parents, pop_smart_score=True)
    _patch_llm_call(monkeypatch, partial)

    with pytest.raises(AggregatorRefused, match="smart_score"):
        llm_judge(cfg, parents)


def test_llm_judge_missing_prompt_template_raises(monkeypatch):
    """If prompt_path points at a file that doesn't exist, refuse
    rather than calling the LLM with a bad prompt."""
    cfg = {**CFG_JUDGE, "prompt_path": "agents/does-not-exist.md"}
    parents = _valid_judge_parents()
    # Don't even patch llm.call — should fail before reaching it
    with pytest.raises(AggregatorRefused, match="template missing"):
        llm_judge(cfg, parents)


def test_llm_judge_no_prompt_path_raises(monkeypatch):
    cfg = {**CFG_JUDGE}
    cfg.pop("prompt_path")
    parents = _valid_judge_parents()
    with pytest.raises(AggregatorRefused, match="no prompt_path"):
        llm_judge(cfg, parents)


def test_llm_judge_fit_score_drives_tier(monkeypatch, tmp_path):
    """The tier returned by the judge is computed from fit_score via
    the agent yaml's `tiers:` config — NOT any other axis."""
    fake_template = tmp_path / "j.md"
    fake_template.write_text("{l1_evaluations}")
    cfg = {**CFG_JUDGE, "prompt_path": "j.md"}
    import src.config as _cfg_mod
    monkeypatch.setattr(_cfg_mod, "GLIMPSE_CONFIGS_DIR", tmp_path)

    parents = _valid_judge_parents()
    # Fit=4.0 (average), other axes high — tier should reflect fit.
    modified = _mutate_valid_response(
        parents,
        fit_score=4.0,
        trust_score=9.5,
        hardworking_score=9.5,
        smart_score=9.5,
    )
    _patch_llm_call(monkeypatch, modified)
    result = llm_judge(cfg, parents)
    assert result["overall_score"] == 4.0
    assert result["tier"] == "below_average"  # 4.0 is below 4.5 avg cutoff


# ---- _format_parent_for_judge: prompt block formatting -----------------


def test_format_parent_scoring_agent_basic():
    out = _format_parent_for_judge("advocate-projects", _valid_scoring_parent(7.5))
    assert "advocate-projects" in out
    assert "7.50" in out  # overall
    assert "skills_match" in out


def test_format_parent_detector_entry():
    out = _format_parent_for_judge("detector-intern", _valid_detector_parent(True))
    assert "detector-intern" in out
    assert "detected: True" in out


def test_format_parent_handles_missing_fields():
    minimal = {"overall_score": 6.0, "scores": {"x": 6.0}}
    out = _format_parent_for_judge("minimal-agent", minimal)
    assert "minimal-agent" in out
    assert "6.00" in out


# ---- dispatcher integration --------------------------------------------


def test_run_aggregator_dispatches_llm_judge(monkeypatch, tmp_path):
    """`run_aggregator({aggregation: "llm_judge", ...})` calls llm_judge."""
    fake_template = tmp_path / "j.md"
    fake_template.write_text("{l1_evaluations}")
    cfg = {**CFG_JUDGE, "prompt_path": "j.md"}
    import src.config as _cfg_mod
    monkeypatch.setattr(_cfg_mod, "GLIMPSE_CONFIGS_DIR", tmp_path)

    parents = _valid_judge_parents()
    _patch_llm_call(monkeypatch, _valid_judge_json(parents))

    result = run_aggregator(cfg, parents)
    assert result["overall_score"] == 7.6
    assert "confidences" in result
    assert "_cost" in result
