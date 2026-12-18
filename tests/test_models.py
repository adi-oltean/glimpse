"""Tests for data models and YAML serialization."""

import tempfile
from datetime import datetime, timezone
from pathlib import Path

from src.models.candidate import (
    Application,
    ApplicationStatus,
    Attachment,
    Candidate,
    CandidateSearchDoc,
    load_candidate_yaml,
    save_candidate_yaml,
)


def test_candidate_defaults():
    c = Candidate(id=1)
    assert c.first_name == ""
    assert c.status == "active"
    assert c.applications == []
    assert c.skills == []
    assert c.composite_score is None


def test_candidate_full():
    c = Candidate(
        id=123,
        first_name="Jane",
        last_name="Doe",
        email="jane@example.invalid",
        company="Example Space",
        title="Firmware Engineer",
        skills=["C", "RTOS", "FPGA"],
        schools=["MIT"],
        companies=["Example Space", "Example Lab"],
        tags=["intern"],
        tier="top",
        composite_score=9.2,
    )
    assert c.id == 123
    assert "intern" in c.tags
    assert c.tier == "top"


def test_application_status():
    app = Application(
        id=1, job_id=100, status=ApplicationStatus.REJECTED,
        rejected_by="Example Reviewer", rejected_at=datetime(2025, 7, 22, tzinfo=timezone.utc),
    )
    assert app.status == ApplicationStatus.REJECTED
    assert app.rejected_by == "Example Reviewer"


def test_yaml_roundtrip():
    c = Candidate(
        id=999,
        first_name="Test",
        last_name="User",
        email="test@example.invalid",
        skills=["Python", "Go"],
        schools=["Sample"],
        applications=[
            Application(
                id=1, job_id=100, status=ApplicationStatus.IN_PROCESS,
                created_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
            )
        ],
        attachments=[
            Attachment(id=1, filename="resume.pdf", local_path="999_resume.pdf")
        ],
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "999.yaml"
        save_candidate_yaml(c, path)
        loaded = load_candidate_yaml(path)
        assert loaded.id == 999
        assert loaded.first_name == "Test"
        assert loaded.skills == ["Python", "Go"]
        assert loaded.schools == ["Sample"]
        assert len(loaded.applications) == 1
        assert loaded.applications[0].status == ApplicationStatus.IN_PROCESS
        assert len(loaded.attachments) == 1
        assert loaded.attachments[0].local_path == "999_resume.pdf"


def test_search_doc_from_candidate():
    c = Candidate(
        id=42,
        first_name="Sample",
        last_name="Applicant",
        title="PCB Designer",
        company="Sample Robotics",
        skills=["Altium", "FPGA", "VHDL"],
        schools=["Example Tech (BSEE, 2020)"],
        companies=["Sample Robotics", "Demo Engineering"],
        applications=[
            Application(id=1, job_id=102, status=ApplicationStatus.IN_PROCESS),
        ],
        synced_at=datetime(2025, 6, 1, tzinfo=timezone.utc),
    )
    job_map = {102: "EE"}
    doc = CandidateSearchDoc.from_candidate(c, job_map)

    assert doc.id == "42"
    assert doc.full_name == "Sample Applicant"
    assert "EE" in doc.job_categories
    assert "in_process" in doc.application_statuses
    assert "Altium" in doc.searchable_text
    assert "Sample Robotics" in doc.searchable_text
    assert doc.synced_at > 0


def test_search_doc_empty_candidate():
    c = Candidate(id=1)
    doc = CandidateSearchDoc.from_candidate(c)
    assert doc.id == "1"
    assert doc.full_name == ""
    assert doc.skills == []
    assert doc.composite_score == 0.0


def test_intern_tag_preserved():
    c = Candidate(id=1, tags=["intern"])
    doc = CandidateSearchDoc.from_candidate(c)
    assert "intern" in doc.tags
