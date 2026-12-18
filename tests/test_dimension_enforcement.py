"""Tests for dimension name enforcement in agent evaluation output.

Plan 18 P3 (F-extra): the lenient "fill missing dim with 5.0" behavior
was deleted because it produced "valid-looking" junk data downstream.
The previous tests for `test_missing_dims_filled_with_5` and
`test_renamed_dims_dropped_and_originals_filled` have been updated to
expect `AgentOutputValidationError` (the new strict behavior).
"""

import pytest

from src.agents.runner import (
    _validate_agent_output, build_agent_prompt, AgentOutputValidationError
)


SAMPLE_CONFIG = {
    "name": "screener-fit",
    "prompt_template": "Evaluate this candidate.\n\nDimensions:\n{dimensions}\n",
    "scoring": {
        "dimensions": [
            {"name": "skills_match", "weight": 0.35, "description": "Technical skills alignment"},
            {"name": "experience_level", "weight": 0.25, "description": "Years and depth"},
            {"name": "domain_relevance", "weight": 0.25, "description": "Industry fit"},
            {"name": "growth_trajectory", "weight": 0.15, "description": "Career growth"},
        ]
    },
}

EXPECTED_DIMS = ["skills_match", "experience_level", "domain_relevance", "growth_trajectory"]


class TestDimensionValidation:
    def test_correct_dims_pass_through(self):
        data = {"scores": {"skills_match": 7.0, "experience_level": 6.0,
                           "domain_relevance": 8.0, "growth_trajectory": 5.0}}
        result = _validate_agent_output(data, 1, expected_dims=EXPECTED_DIMS)
        assert set(result["scores"].keys()) == set(EXPECTED_DIMS)

    def test_extra_dims_dropped(self):
        data = {"scores": {"skills_match": 7.0, "experience_level": 6.0,
                           "domain_relevance": 8.0, "growth_trajectory": 5.0,
                           "project_complexity": 9.0, "resume_credibility": 4.0}}
        result = _validate_agent_output(data, 1, expected_dims=EXPECTED_DIMS)
        assert set(result["scores"].keys()) == set(EXPECTED_DIMS)
        assert "project_complexity" not in result["scores"]

    def test_extra_justifications_also_dropped(self):
        data = {"scores": {"skills_match": 7.0, "experience_level": 6.0,
                           "domain_relevance": 8.0, "growth_trajectory": 5.0,
                           "invented_dim": 3.0},
                "justifications": {"skills_match": "good", "invented_dim": "bad"}}
        result = _validate_agent_output(data, 1, expected_dims=EXPECTED_DIMS)
        assert "invented_dim" not in result["justifications"]
        assert "skills_match" in result["justifications"]

    def test_missing_dims_raise(self):
        """Plan 18 F-extra: missing dimensions now raise instead of being
        silently filled with 5.0 (the old behavior was the source of
        "all dimensions = 5.0" junk data when JSON parsing failed)."""
        data = {"scores": {"skills_match": 7.0, "experience_level": 6.0}}
        with pytest.raises(AgentOutputValidationError, match="missing required"):
            _validate_agent_output(data, 1, expected_dims=EXPECTED_DIMS)

    def test_no_expected_dims_skips_enforcement(self):
        data = {"scores": {"anything": 7.0, "goes": 3.0}}
        result = _validate_agent_output(data, 1, expected_dims=None)
        assert set(result["scores"].keys()) == {"anything", "goes"}

    def test_renamed_dims_dropped_then_missing_raises(self):
        """LLM renames dimensions — extras dropped, then missing originals
        cause a raise (strict mode). Previously the missing originals
        were silently filled with 5.0."""
        data = {"scores": {"technical_skills_match": 7.0, "experience_level": 6.0,
                           "domain_relevance": 8.0, "career_trajectory": 5.0}}
        with pytest.raises(AgentOutputValidationError, match="missing required"):
            _validate_agent_output(data, 1, expected_dims=EXPECTED_DIMS)


class TestPromptDimensionKeys:
    def test_prompt_contains_exact_dimension_names(self):
        prompt = build_agent_prompt(SAMPLE_CONFIG, "candidate profile text")
        assert '"skills_match": float' in prompt
        assert '"experience_level": float' in prompt
        assert '"domain_relevance": float' in prompt
        assert '"growth_trajectory": float' in prompt

    def test_prompt_does_not_contain_generic_placeholder(self):
        prompt = build_agent_prompt(SAMPLE_CONFIG, "candidate profile text")
        assert '"dimension_name": score_float' not in prompt

    def test_prompt_with_no_dimensions_uses_fallback(self):
        config = {"name": "test", "prompt_template": "{dimensions}", "scoring": {}}
        prompt = build_agent_prompt(config, "candidate profile text")
        assert '"dimension_name": float' in prompt
