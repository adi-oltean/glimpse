"""Tests for the detector framework in src/agents/runner.py.

See docs/plans/17-detector-framework.md.
"""

import json

from src.agents.runner import parse_agent_response


DETECTOR_CONFIG = {
    "name": "detector-intern",
    "type": "detector",
    "layer": "L1",
    "tag": "intern",
    # No detected_field — should default to f"is_{tag}" = "is_intern"
}

DETECTOR_CONFIG_WITH_FIELD = {
    "name": "detector-senior",
    "type": "detector",
    "layer": "L1",
    "tag": "senior",
    "detected_field": "is_senior_engineer",  # explicit override
}

SCORING_CONFIG = {
    "name": "advocate-projects",
    "type": "advocate",
    "layer": "L1",
    "scoring": {
        "dimensions": [
            {"name": "technical_depth"},
            {"name": "ownership"},
        ],
    },
}


def _resp(payload: dict) -> str:
    return f"```json\n{json.dumps(payload)}\n```"


# ---- detector: tag-default field name --------------------------------------


def test_detector_is_intern_true_extracts_detected_true():
    """Default detected_field is `is_<tag>` → `is_intern` for tag=intern."""
    resp = _resp({
        "is_intern": True,
        "confidence": "high",
        "reason": "Expected graduation May 2027",
    })
    evaluation, extracted = parse_agent_response(resp, DETECTOR_CONFIG, 1001, blind=True)
    assert extracted.get("detected") is True
    assert extracted.get("confidence") == "high"
    assert extracted.get("reason") == "Expected graduation May 2027"
    # Evaluation itself remains "empty" in scoring fields — that's fine for detectors
    assert evaluation.overall_score is None
    assert evaluation.scores == {}


def test_detector_is_intern_false_extracts_detected_false():
    resp = _resp({
        "is_intern": False,
        "confidence": "high",
        "reason": "Graduated 2021",
    })
    evaluation, extracted = parse_agent_response(resp, DETECTOR_CONFIG, 1001, blind=True)
    assert extracted.get("detected") is False
    # Make sure it's an explicit False, not missing — agents_needing_eval distinguishes these.
    assert "detected" in extracted


def test_detector_missing_field_no_detected_marker():
    """If the model didn't return is_intern at all, framework leaves extracted empty."""
    resp = _resp({"confidence": "low", "reason": "Could not determine"})
    evaluation, extracted = parse_agent_response(resp, DETECTOR_CONFIG, 1001, blind=True)
    assert "detected" not in extracted


# ---- detector: explicit detected_field override ----------------------------


def test_detector_explicit_detected_field_override():
    resp = _resp({"is_senior_engineer": True, "confidence": "high"})
    _, extracted = parse_agent_response(resp, DETECTOR_CONFIG_WITH_FIELD, 1001, blind=True)
    assert extracted.get("detected") is True
    # Wrong field name should be ignored
    resp2 = _resp({"is_senior": True})  # would be the default for tag=senior
    _, extracted2 = parse_agent_response(resp2, DETECTOR_CONFIG_WITH_FIELD, 1001, blind=True)
    assert "detected" not in extracted2


# ---- scoring agents: detector branch must NOT activate ---------------------


def test_scoring_agent_does_not_get_detected_field():
    """A scoring agent's response should never produce extracted.detected."""
    resp = _resp({
        "scores": {"technical_depth": 8.0, "ownership": 7.5},
        "overall_score": 7.75,
        "justifications": {"technical_depth": "...", "ownership": "..."},
        "key_strengths": ["a", "b"],
        "red_flags": [],
        "brief": "Solid candidate",
    })
    evaluation, extracted = parse_agent_response(resp, SCORING_CONFIG, 1001, blind=True)
    assert "detected" not in extracted
    assert evaluation.overall_score == 7.75
    assert evaluation.scores == {"technical_depth": 8.0, "ownership": 7.5}


def test_scoring_agent_with_is_intern_field_ignored():
    """If a scoring agent's response somehow contains is_intern, the framework
    must NOT mistakenly populate detected — only type=detector triggers it.
    """
    resp = _resp({
        "scores": {"technical_depth": 8.0, "ownership": 7.5},
        "overall_score": 7.75,
        "is_intern": True,  # spurious — should be ignored for non-detector
    })
    _, extracted = parse_agent_response(resp, SCORING_CONFIG, 1001, blind=True)
    assert "detected" not in extracted
