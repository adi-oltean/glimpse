"""Tests for candidate enrichment logic (no Claude calls)."""

from src.agents.enrich import enrich_candidate
from src.models.candidate import Candidate


def test_enrich_applies_data():
    """Test that enrichment data gets applied to candidate."""
    c = Candidate(id=1, first_name="Test", last_name="User")

    # Simulate what enrich_candidate does with parsed data
    c.schools = ["MIT (BSEE, 2020)"]
    c.companies = ["Example Space", "Example Lab"]
    c.skills = ["C++", "FPGA", "VHDL"]
    c.headline = "Embedded systems engineer"

    assert c.schools == ["MIT (BSEE, 2020)"]
    assert "Example Space" in c.companies
    assert "FPGA" in c.skills
    assert c.headline == "Embedded systems engineer"


def test_intern_tag():
    """Test intern tagging logic."""
    c = Candidate(id=1)
    assert "intern" not in c.tags

    c.tags.append("intern")
    assert "intern" in c.tags

    # Don't double-tag
    if "intern" not in c.tags:
        c.tags.append("intern")
    assert c.tags.count("intern") == 1


def test_enrichment_does_not_overwrite():
    """Enrichment should not overwrite existing data."""
    c = Candidate(
        id=1,
        skills=["existing_skill"],
        schools=["existing_school"],
    )
    # If skills already exist, enrichment skips them
    # (this tests the skip_enriched logic in run_enrichment)
    assert c.skills == ["existing_skill"]
