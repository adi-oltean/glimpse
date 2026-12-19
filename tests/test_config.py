"""Tests for configuration loading."""

from src.config import (
    CANDIDATES_DIR,
    PROJECT_ROOT,
    GLIMPSE_CONFIGS_DIR,
    GLIMPSE_DATA_DIR,
    load_all_job_configs,
)


def test_project_root_exists():
    assert PROJECT_ROOT.exists()


def test_data_dirs_defined():
    assert CANDIDATES_DIR.name == "candidates"
    assert GLIMPSE_DATA_DIR.exists()
    assert GLIMPSE_CONFIGS_DIR.exists()


def test_load_job_configs():
    configs = load_all_job_configs()
    assert len(configs) >= 3
    names = [c.name for c in configs]
    assert "software-engineer" in names
    assert "electrical-engineer" in names
    assert "power-electrical-engineer" in names


def test_job_config_has_ids():
    from src.config import load_job_configs
    configs = load_job_configs()
    for c in configs:
        assert len(c.greenhouse_job_ids) > 0, f"{c.name} has no job IDs"
