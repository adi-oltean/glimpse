"""Test that stage names are consistent across all locations.

This catches bugs like the pre-screen stage name mismatch that wasted 30+ min.
"""

import re
from pathlib import Path


def _extract_stage_names_from_python(path: Path, pattern: str) -> set[str]:
    """Extract stage names from a Python file matching a pattern."""
    content = path.read_text()
    matches = re.findall(pattern, content)
    return set(matches)


def test_stages_in_state_db():
    """STAGES list exists and has expected stages."""
    from src.state_db import STAGES
    assert "txt" in STAGES
    assert "md" in STAGES
    assert "enrich" in STAGES
    assert "pre-screen" in STAGES
    assert "screen" in STAGES
    assert "eval" in STAGES


def test_stage_deps_match_stages():
    """Every stage in STAGE_DEPS is in STAGES."""
    from src.state_db import STAGES, STAGE_DEPS
    for stage in STAGE_DEPS:
        assert stage in STAGES, f"STAGE_DEPS has '{stage}' not in STAGES"
    for stage in STAGES:
        assert stage in STAGE_DEPS, f"STAGES has '{stage}' not in STAGE_DEPS"


def test_display_names_match_stages():
    """Every stage in DISPLAY_NAMES is in STAGES."""
    from src.state_db import STAGES, DISPLAY_NAMES
    for stage in DISPLAY_NAMES:
        assert stage in STAGES, f"DISPLAY_NAMES has '{stage}' not in STAGES"


def test_api_status_stage_names():
    """stage_names in api/main.py status endpoint match STAGES."""
    content = Path("src/api/main.py").read_text()
    # Find stage_names = ["txt", "md", ...]
    match = re.search(r'stage_names\s*=\s*\[(.*?)\]', content)
    assert match, "stage_names not found in api/main.py"
    names = re.findall(r'"([^"]+)"', match.group(1))
    from src.state_db import STAGES
    for stage in STAGES:
        assert stage in names, f"STAGES '{stage}' missing from api/main.py stage_names"


def test_api_pipeline_state_stages():
    """Pipeline-state endpoint stage list matches STAGES."""
    content = Path("src/api/main.py").read_text()
    # Find for stage in ["txt", "md", ...]
    match = re.search(r'for stage in \[(.*?)\].*pipeline.state', content, re.DOTALL)
    if match:
        names = re.findall(r'"([^"]+)"', match.group(1))
        from src.state_db import STAGES
        for stage in STAGES:
            assert stage in names, f"STAGES '{stage}' missing from pipeline-state endpoint"


def test_status_html_stage_order():
    """stageOrder in status.html includes all STAGES."""
    content = Path("frontend/status.html").read_text()
    match = re.search(r'stageOrder\s*=\s*\[(.*?)\]', content)
    assert match, "stageOrder not found in status.html"
    names = re.findall(r"'([^']+)'", match.group(1))
    from src.state_db import STAGES, DISPLAY_NAMES
    for stage in STAGES:
        dname = DISPLAY_NAMES.get(stage, stage)
        assert stage in names or dname in names, \
            f"STAGES '{stage}' (display: '{dname}') missing from status.html stageOrder"


def test_detail_js_stage_names():
    """The stage label map on the detail page includes all stages."""
    content = Path("frontend/static/detail.js").read_text()
    labels = re.search(r"const stageNames\s*=\s*\{([^}]+)\}", content)
    assert labels
    from src.state_db import STAGES
    for stage in STAGES:
        assert re.search(rf"(?:^|,)\s*['\"]?{re.escape(stage)}['\"]?\s*:", labels.group(1)), stage


def test_no_orphan_stage_references():
    """No Python file references a stage name that's not in STAGES."""
    from src.state_db import STAGES
    valid = set(STAGES) | {"ranking", "indexing", "sync", "eval-composite",
                            "consistency", "jd_sync"}
    # These are stage-like names used in specific contexts
    # Don't flag agent stage names like eval-advocate-education
