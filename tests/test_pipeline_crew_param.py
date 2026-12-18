"""Verify all pipeline stages pass the crew parameter."""

import re
from pathlib import Path


def test_pipeline_passes_crew_to_screening():
    """Pipeline passes --set to both screening phases."""
    content = Path("scripts/run_pipeline.py").read_text()
    assert '--set", crew_name' in content or "--set\", crew_name" in content


def test_pipeline_passes_crew_to_eval_agents():
    """Pipeline passes --set to eval agent stages."""
    content = Path("scripts/run_pipeline.py").read_text()
    # Should have: "--set", crew_name in eval agent command
    assert '"--set", crew_name' in content


def test_pipeline_passes_crew_to_composite():
    """Pipeline passes --set to eval-composite."""
    content = Path("scripts/run_pipeline.py").read_text()
    # Find eval-composite command
    match = re.search(r'eval-composite.*?\]', content, re.DOTALL)
    assert match, "eval-composite stage not found"
    assert "crew_name" in match.group(), "eval-composite missing crew_name parameter"


def test_eval_composite_uses_crew_in_get_work():
    """eval_composite passes crew to get_work."""
    content = Path("src/agents/eval_composite.py").read_text()
    assert "crew=" in content or "agent_crew.name" in content


def test_screen_uses_crew_in_get_work():
    """screen.py passes crew to get_work."""
    content = Path("src/agents/screen.py").read_text()
    assert "crew=" in content


def test_no_crew_aware_get_work_without_crew():
    """No crew-aware stage calls get_work without crew parameter."""
    import re
    crew_stage_files = [
        "src/agents/screen.py",
        "src/agents/eval_agent.py",
        "src/agents/eval_composite.py",
        "src/agents/evaluate.py",
    ]
    for filepath in crew_stage_files:
        content = Path(filepath).read_text()
        calls = re.findall(r'get_work\([^)]+\)', content)
        for call in calls:
            if any(stage in call for stage in ['"eval"', '"screen"', '"pre-screen"']):
                assert "crew=" in call, (
                    f"{filepath}: get_work for crew-aware stage missing crew=: {call}"
                )
