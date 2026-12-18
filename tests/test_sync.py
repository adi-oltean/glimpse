"""Tests for Greenhouse sync logic (no API calls)."""

from datetime import datetime, timezone

from src.greenhouse.sync import merge_candidate, _parse_application
from src.models.candidate import Application, ApplicationStatus, Candidate


def test_parse_application_basic():
    app = _parse_application({
        "id": 100,
        "job_id": 101,
        "stage_name": "Phone Screen",
        "status": "in_process",
        "created_at": "2025-01-01T00:00:00Z",
        "updated_at": "2025-01-02T00:00:00Z",
    })
    assert app.id == 100
    assert app.status == ApplicationStatus.IN_PROCESS
    assert app.stage_name == "Phone Screen"


def test_parse_application_rejected_with_details():
    rejection_details = {
        100: {
            "rejected_at": "2025-07-22T12:00:00Z",
            "rejected_by_name": "Example Reviewer",
        }
    }
    app = _parse_application(
        {"id": 100, "job_id": 1, "status": "rejected", "rejected_at": "2025-07-22T12:00:00Z"},
        rejection_details=rejection_details,
    )
    assert app.status == ApplicationStatus.REJECTED
    assert app.rejected_by == "Example Reviewer"


def test_merge_new_candidate():
    c = merge_candidate(
        existing=None,
        gh_candidate={
            "id": 42,
            "first_name": "Test",
            "last_name": "User",
            "company": "ACME",
            "title": "Engineer",
            "email_addresses": [{"value": "test@example.invalid"}],
            "phone_numbers": [],
            "tags": ["tag1"],
        },
        applications=[
            {"id": 1, "job_id": 100, "status": "in_process",
             "stage_name": "Applied", "created_at": "2025-01-01T00:00:00Z",
             "updated_at": "2025-01-01T00:00:00Z"},
        ],
        attachments=[
            {"id": 10, "filename": "resume.pdf"},
        ],
    )
    assert c.id == 42
    assert c.first_name == "Test"
    assert c.email == "test@example.invalid"
    assert len(c.applications) == 1
    assert len(c.attachments) == 1
    assert c.greenhouse_url == "https://app8.greenhouse.io/people/42"


def test_merge_preserves_enrichment():
    existing = Candidate(
        id=42,
        first_name="Old",
        last_name="Name",
        skills=["Python", "FPGA"],
        schools=["MIT"],
        companies=["Example Space"],
        headline="Great engineer",
        tier="top",
        composite_score=8.5,
    )
    merged = merge_candidate(
        existing=existing,
        gh_candidate={
            "id": 42,
            "first_name": "New",
            "last_name": "Name",
            "company": "NewCo",
            "email_addresses": [],
            "phone_numbers": [],
            "tags": [],
        },
        applications=[],
        attachments=[],
    )
    # GH fields updated
    assert merged.first_name == "New"
    assert merged.company == "NewCo"
    # Enriched fields preserved
    assert merged.skills == ["Python", "FPGA"]
    assert merged.schools == ["MIT"]
    assert merged.headline == "Great engineer"
    assert merged.tier == "top"
    assert merged.composite_score == 8.5


def test_merge_preserves_dropped_status():
    existing = Candidate(id=42, status="dropped")
    merged = merge_candidate(
        existing=existing,
        gh_candidate={"id": 42, "first_name": "X", "last_name": "Y",
                      "email_addresses": [], "phone_numbers": [], "tags": []},
        applications=[],
        attachments=[],
    )
    assert merged.status == "dropped"
