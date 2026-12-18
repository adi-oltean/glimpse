"""Tests for candidate_paths — central path resolver."""

from src.candidate_paths import (
    candidate_dir,
    cv_path,
    evaluations_dir,
    get_resume_text,
    profile_path,
    resume_md_path,
    resume_txt_path,
    screening_path,
    state_path,
)


def test_profile_path():
    p = profile_path(12345)
    assert p.name == "profile.yaml"
    assert p.parent.name == "12345"


def test_resume_paths():
    assert resume_txt_path(99).name == "resume.txt"
    assert resume_md_path(99).name == "resume.md"
    assert resume_txt_path(99).parent.name == "99"


def test_state_path():
    p = state_path(42)
    assert p.name == "state.yaml"
    assert p.parent.name == "42"


def test_screening_path():
    p = screening_path(42)
    assert p.name == "screening.yaml"


def test_evaluations_dir():
    p = evaluations_dir(42)
    assert p.name == "evaluations"
    assert p.parent.name == "42"


def test_candidate_dir_creates(test_data_dir):
    d = candidate_dir(99999)
    assert d.exists()
    assert d.is_dir()
    assert d.name == "99999"


def test_cv_path_finds_pdf(test_data_dir):
    assert cv_path(1001) is not None
    assert cv_path(1001).name == "cv.pdf"


def test_cv_path_returns_none(test_data_dir):
    assert cv_path(1004) is None


def test_get_resume_text_prefers_md(test_data_dir):
    text = get_resume_text(1001)
    assert "Markdown" in text


def test_get_resume_text_falls_back_to_txt(test_data_dir):
    text = get_resume_text(1002)
    assert "Resume text for candidate 1002" in text


def test_get_resume_text_empty(test_data_dir):
    assert get_resume_text(1004) == ""


def test_fixture_candidates_exist(test_data_dir):
    from src.candidate_paths import CANDIDATES_BASE
    assert CANDIDATES_BASE == test_data_dir
    assert sorted(d.name for d in CANDIDATES_BASE.iterdir()) == ["1001", "1002", "1003", "1004"]
