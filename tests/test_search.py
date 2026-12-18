"""Tests for Typesense schema and indexer logic (no running Typesense needed)."""

from src.search.typesense_client import CANDIDATES_SCHEMA
from src.search.indexer import candidate_to_document, _build_job_category_map
from src.models.candidate import Candidate, Application, ApplicationStatus
from src.config import load_all_job_configs


def test_schema_has_required_fields():
    field_names = {f["name"] for f in CANDIDATES_SCHEMA["fields"]}
    required = {
        "full_name", "first_name", "last_name", "company", "title",
        "schools", "companies", "skills", "tags",
        "job_categories", "application_statuses", "status",
        "searchable_text", "resume_text",
        "applied_at",
    }
    # Global tier and composite_score are BANNED — must NOT be in schema
    assert "tier" not in field_names, "Global 'tier' field must not be in schema"
    assert "composite_score" not in field_names, "Global 'composite_score' must not be in schema"
    assert required.issubset(field_names), f"Missing: {required - field_names}"


def test_schema_faceted_fields():
    faceted = {f["name"] for f in CANDIDATES_SCHEMA["fields"] if f.get("facet")}
    expected_facets = {"company", "schools", "companies", "skills", "tags",
                       "job_categories", "application_statuses", "status"}
    assert expected_facets.issubset(faceted), f"Missing facets: {expected_facets - faceted}"


def test_schema_default_sort():
    assert CANDIDATES_SCHEMA["default_sorting_field"] == "applied_at"


def test_schema_per_crew_score_fields():
    """Per-crew refactor (plan 13): one Typesense collection per crew with
    plain field names. The dynamic `score_.*`/`tier_.*` regex fields from
    the pre-plan-13 design are gone; in their place are plain
    `eval_score`, `screen_score`, etc."""
    field_names = {f["name"] for f in CANDIDATES_SCHEMA["fields"]}
    expected_score_fields = {"eval_score", "screen_score", "prescreen_score"}
    expected_tier_fields = {"eval_tier", "screen_tier", "prescreen_tier"}
    assert expected_score_fields.issubset(field_names), \
        f"Missing plain score fields: {expected_score_fields - field_names}"
    assert expected_tier_fields.issubset(field_names), \
        f"Missing plain tier fields: {expected_tier_fields - field_names}"


def test_build_job_category_map():
    configs = load_all_job_configs()
    jmap = _build_job_category_map(configs)
    assert 101 in jmap  # software
    assert 102 in jmap  # EE
    assert 103 in jmap  # power EE


def test_candidate_to_document():
    c = Candidate(
        id=42,
        first_name="Jane",
        last_name="Doe",
        title="Engineer",
        company="Example Space",
        skills=["C++"],
        applications=[
            Application(id=1, job_id=101, status=ApplicationStatus.IN_PROCESS),
        ],
    )
    jmap = {101: "software"}
    doc = candidate_to_document(c, jmap)

    assert doc["id"] == "42"
    assert doc["full_name"] == "Jane Doe"
    assert "software" in doc["job_categories"]
    assert "C++" in doc["skills"]
    # Global composite_score and tier must NOT be in document
    assert "composite_score" not in doc
    assert "tier" not in doc


def test_candidate_to_document_with_resume():
    c = Candidate(id=1, first_name="A", last_name="B")
    doc = candidate_to_document(c, resume_text="Worked at Example Air on avionics")
    assert "Example Air" in doc["resume_text"]
    assert doc["searchable_text"]  # should have at least the name
