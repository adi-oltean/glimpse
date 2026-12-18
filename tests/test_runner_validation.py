"""Deep coverage for `_validate_agent_output` and `parse_agent_response`
strictness in `src/agents/runner.py` (plan 18 P3 / F-extra).

Verifies that the silent-fix patterns S1, S2, S3, S4 from the plan are
deleted: bad model output now raises `AgentOutputValidationError` instead
of being smoothed over.
"""

from __future__ import annotations

import json

import pytest

from src.agents.runner import (
    AgentOutputValidationError,
    _validate_agent_output,
    parse_agent_response,
)


def _scoring_config(dims: list[str]) -> dict:
    return {
        "name": "test-agent",
        "type": "scorer",
        "scoring": {"dimensions": [{"name": d} for d in dims]},
    }


def _wrap_json(data: dict) -> str:
    return f"```json\n{json.dumps(data)}\n```"


# ---- S1: missing dimensions raise -----------------------------------------


def test_missing_one_dimension_raises():
    data = {"scores": {"dim1": 7.0}, "overall_score": 7.0}
    with pytest.raises(AgentOutputValidationError, match="missing required"):
        _validate_agent_output(data, candidate_id=1001,
                               expected_dims=["dim1", "dim2"])


def test_missing_multiple_dimensions_raises():
    data = {"scores": {}, "overall_score": 5.0}
    with pytest.raises(AgentOutputValidationError, match="missing required"):
        _validate_agent_output(data, candidate_id=1001,
                               expected_dims=["dim1", "dim2", "dim3"])


def test_no_expected_dims_means_no_dimension_check():
    """If the agent has no scoring config, dimension check is skipped."""
    data = {"scores": {"some_field": 7.0}, "overall_score": 7.0}
    result = _validate_agent_output(data, candidate_id=1001, expected_dims=None)
    assert result["scores"] == {"some_field": 7.0}


def test_extra_dimensions_dropped_silently():
    """Extra dimensions (not in spec) are dropped, not an error."""
    data = {
        "scores": {"dim1": 7.0, "extra": 5.5},
        "justifications": {"dim1": "good", "extra": "should be dropped"},
        "overall_score": 7.0,
    }
    result = _validate_agent_output(data, candidate_id=1001,
                                    expected_dims=["dim1"])
    assert "extra" not in result["scores"]
    assert "extra" not in result["justifications"]
    assert result["scores"] == {"dim1": 7.0}


# ---- S2: out-of-range / non-numeric scores raise --------------------------


def test_score_above_10_raises():
    data = {"scores": {"dim1": 11.5}, "overall_score": 8.0}
    with pytest.raises(AgentOutputValidationError, match="out-of-range"):
        _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])


def test_score_below_0_raises():
    data = {"scores": {"dim1": -1.0}, "overall_score": 5.0}
    with pytest.raises(AgentOutputValidationError, match="out-of-range"):
        _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])


def test_score_at_boundary_zero_passes():
    data = {"scores": {"dim1": 0.0}, "overall_score": 5.0}
    result = _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])
    assert result["scores"]["dim1"] == 0.0


def test_score_at_boundary_ten_passes():
    data = {"scores": {"dim1": 10.0}, "overall_score": 5.0}
    result = _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])
    assert result["scores"]["dim1"] == 10.0


def test_non_numeric_score_raises():
    data = {"scores": {"dim1": "high"}, "overall_score": 5.0}
    with pytest.raises(AgentOutputValidationError, match="non-numeric score"):
        _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])


def test_none_score_raises():
    data = {"scores": {"dim1": None}, "overall_score": 5.0}
    with pytest.raises(AgentOutputValidationError, match="non-numeric score"):
        _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])


def test_int_score_normalized_to_float():
    data = {"scores": {"dim1": 7}, "overall_score": 7}
    result = _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])
    assert result["scores"]["dim1"] == 7.0
    assert isinstance(result["scores"]["dim1"], float)


# ---- S3: invalid overall_score raises -------------------------------------


def test_overall_score_above_10_raises():
    data = {"scores": {"dim1": 7.0}, "overall_score": 11.0}
    with pytest.raises(AgentOutputValidationError, match="out-of-range"):
        _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])


def test_overall_score_below_0_raises():
    data = {"scores": {"dim1": 7.0}, "overall_score": -2.0}
    with pytest.raises(AgentOutputValidationError, match="out-of-range"):
        _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])


def test_overall_score_non_numeric_raises():
    data = {"scores": {"dim1": 7.0}, "overall_score": "high"}
    with pytest.raises(AgentOutputValidationError, match="non-numeric overall_score"):
        _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])


def test_overall_score_explicit_none_allowed():
    """Detector agents legitimately have overall_score=None."""
    data = {"scores": {"dim1": 7.0}, "overall_score": None}
    result = _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])
    assert result["overall_score"] is None


def test_overall_score_missing_key_allowed():
    """If overall_score key isn't present at all, that's also OK
    (detector outputs)."""
    data = {"scores": {"dim1": 7.0}}
    result = _validate_agent_output(data, candidate_id=1001, expected_dims=["dim1"])
    assert "overall_score" not in result or result.get("overall_score") is None


# ---- S4: parse failure raises (no more silent {} fallback) -----------------


def test_unparseable_json_raises():
    bad = "this is not JSON at all"
    config = _scoring_config(["dim1"])
    with pytest.raises(AgentOutputValidationError, match="Failed to parse"):
        parse_agent_response(bad, config, candidate_id=1001, blind=True)


def test_truncated_json_raises():
    bad = '{"scores": {"dim1": 7.0'  # missing closing
    config = _scoring_config(["dim1"])
    with pytest.raises(AgentOutputValidationError):
        parse_agent_response(bad, config, candidate_id=1001, blind=True)


def test_valid_json_with_missing_dims_raises():
    """The parser succeeds but the validator catches the missing dimension."""
    response = _wrap_json({"scores": {"dim1": 7.0}, "overall_score": 7.0})
    config = _scoring_config(["dim1", "dim2"])
    with pytest.raises(AgentOutputValidationError, match="missing required"):
        parse_agent_response(response, config, candidate_id=1001, blind=True)


def test_valid_json_with_complete_data_passes():
    """Full happy path."""
    response = _wrap_json({
        "scores": {"dim1": 7.0, "dim2": 8.5},
        "overall_score": 7.75,
        "justifications": {"dim1": "good", "dim2": "great"},
        "brief": "Solid candidate",
        "key_strengths": ["a", "b"],
        "red_flags": [],
    })
    config = _scoring_config(["dim1", "dim2"])
    evaluation, _ = parse_agent_response(response, config, candidate_id=1001, blind=True)
    assert evaluation.overall_score == 7.75
    assert evaluation.scores == {"dim1": 7.0, "dim2": 8.5}


def test_long_justification_truncated():
    """Defensive: prompt-injection stuffing is still truncated to 2000 chars."""
    response = _wrap_json({
        "scores": {"dim1": 7.0},
        "overall_score": 7.0,
        "justifications": {"dim1": "x" * 5000},
    })
    config = _scoring_config(["dim1"])
    evaluation, _ = parse_agent_response(response, config, candidate_id=1001, blind=True)
    assert len(evaluation.justifications["dim1"]) == 2000


# ---- AgentOutputValidationError is a ValueError subclass ------------------


def test_validation_error_is_value_error():
    """Existing exception handlers that catch ValueError still work."""
    assert issubclass(AgentOutputValidationError, ValueError)
