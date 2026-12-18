"""Shared test fixtures.

All tests that touch candidate data use a temporary directory,
not the real rec-data/candidates/.
"""

import os
import tempfile
from pathlib import Path

import pytest
import yaml

from scripts.generate_demo import write_config

# Never read a developer's .env, job definitions or applicant files in unit tests.
_sandbox = tempfile.TemporaryDirectory()
_root = Path(_sandbox.name)
(_root / "rec-data" / "candidates").mkdir(parents=True)
write_config(_root / "rec-config")
os.environ.update(REC_DEMO="1", REC_DATA_DIR=str(_root / "rec-data"),
                  REC_CONFIGS_DIR=str(_root / "rec-config"))

import src.candidate_paths as cp
import src.config as cfg


@pytest.fixture
def test_data_dir(tmp_path):
    """Provides a temporary candidates dir with a few sample candidates.

    Patches CANDIDATES_DIR and CANDIDATES_BASE so all path helpers
    point to the temp dir. Restores originals after the test.
    """
    candidates = tmp_path / "candidates"
    candidates.mkdir()

    # Create sample candidates
    for cid, has_cv, has_txt, has_md in [
        (1001, True, True, True),
        (1002, True, True, False),
        (1003, True, False, False),
        (1004, False, False, False),  # no CV
    ]:
        cdir = candidates / str(cid)
        cdir.mkdir()

        # Profile
        profile = {
            "id": cid,
            "first_name": f"Test{cid}",
            "last_name": "User",
            "email": f"test{cid}@example.invalid",
            "applications": [],
            "attachments": [],
            "tags": [],
            "skills": ["Python"] if cid == 1001 else [],
            "schools": [],
            "companies": [],
            "status": "active",
        }
        with open(cdir / "profile.yaml", "w") as f:
            yaml.dump(profile, f)

        if has_cv:
            (cdir / "cv.pdf").write_text("fake pdf content")
        if has_txt:
            (cdir / "resume.txt").write_text(f"Resume text for candidate {cid}")
        if has_md:
            (cdir / "resume.md").write_text(f"# Resume for {cid}\n\nMarkdown content")

        # State
        state = {}
        if has_txt:
            state["txt"] = {"ok": True, "at": "2026-01-01T00:00:00Z"}
        if has_md:
            state["md"] = {"ok": True, "at": "2026-01-01T00:00:00Z"}
        if state:
            with open(cdir / "state.yaml", "w") as f:
                yaml.dump(state, f)

    old_candidates_dir = cfg.CANDIDATES_DIR
    old_candidates_base = cp.CANDIDATES_BASE

    cfg.CANDIDATES_DIR = candidates
    cp.CANDIDATES_BASE = candidates

    yield candidates

    cfg.CANDIDATES_DIR = old_candidates_dir
    cp.CANDIDATES_BASE = old_candidates_base
