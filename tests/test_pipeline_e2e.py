"""Exercise the synthetic example without accessing an ATS, network or API key."""

import subprocess
import sys

import pytest
import yaml


def generate(output):
    return subprocess.run(
        [sys.executable, "-m", "scripts.generate_demo", "--count", "4", "--as-of",
         "2026-01-02", "--output", str(output)], capture_output=True, text=True,
    )


def test_demo(tmp_path):
    output = tmp_path / "example"
    result = generate(output)
    assert result.returncode == 0, result.stderr
    data = output / "glimpse-data"
    config = output / "glimpse-config"
    assert (data / ".synthetic").exists() and (config / ".synthetic").exists()
    assert len(list((data / "candidates").iterdir())) == 4
    assert generate(output).returncode != 0

    from src.agent_crews import load_agent_crew
    from src.models.candidate import load_candidate_yaml
    from src.search.incremental_index import _add_crew_scores
    from src.search.indexer import candidate_to_document
    crew = load_agent_crew("v2-default")
    for directory in (data / "candidates").iterdir():
        profile = load_candidate_yaml(directory / "profile.yaml")
        assert profile.email.endswith("@example.invalid")
        assert not profile.greenhouse_url and not profile.phone
        state = yaml.safe_load((directory / "state.yaml").read_text())
        evaluation = state["eval"][crew.name]
        assert evaluation["crew_hash"] == crew.crew_hash()
        for name, result in evaluation["agents"].items():
            assert result["input_hash"] == crew.agent_input_hash(name, state)
            record = yaml.safe_load((directory / result["output_path"]).read_text())
            assert record["candidate_id"] == profile.id
            assert record["model"] == "simulated"
        doc = candidate_to_document(profile)
        _add_crew_scores(doc, state, crew.name)
        assert doc["eval_score"] == doc["judge_fit"]


@pytest.mark.anyio
async def test_demo_has_no_live_actions(monkeypatch, anyio_backend):
    import httpx
    from src.api.main import app
    from src.config import get_greenhouse_config
    from src.llm import _get_client
    from src.slack_notify import _get_config

    monkeypatch.setenv("GREENHOUSE_CLIENT_ID", "example")
    monkeypatch.setenv("GREENHOUSE_CLIENT_SECRET", "example")
    with pytest.raises(RuntimeError, match="disabled"):
        get_greenhouse_config()
    with pytest.raises(RuntimeError, match="disabled"):
        _get_client()
    assert _get_config() == ("", "")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        home = await client.get("/")
        assert home.status_code == 200
        assert 'data-demo="true"' in home.text
        assert "Glimpse" in home.text and "Synthetic demo" in home.text
        for action in ("reject", "unreject", "advance"):
            response = await client.post(f"/api/candidates/1001/{action}")
            assert response.status_code == 403


def test_no_partial_output(tmp_path):
    existing = tmp_path / "glimpse-data"
    existing.mkdir()
    sentinel = existing / "test.txt"
    sentinel.write_text("untouched")
    assert generate(tmp_path).returncode != 0
    assert not (tmp_path / "glimpse-config").exists()
    assert sentinel.read_text() == "untouched"
