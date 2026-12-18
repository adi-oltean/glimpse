"""Tests for pipeline state tracking."""

import tempfile
from pathlib import Path

import yaml


def test_state_roundtrip(test_data_dir):
    """Write and read pipeline state."""
    from src.pipeline_state import load_state, save_state

    assert load_state(1001) != {}  # has state from fixture

    save_state(1001, {"txt": {"ok": True, "hash": "abc123"}})
    state = load_state(1001)
    assert state["txt"]["ok"] is True
    assert state["txt"]["hash"] == "abc123"


def test_locked_read_write():
    """Test the locked read-modify-write mechanism."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "test.yaml"
        from src.pipeline_state import _locked_read_write

        def add_txt(state):
            state["txt"] = {"ok": True}
            return state
        result = _locked_read_write(path, add_txt)
        assert result["txt"]["ok"] is True

        def add_md(state):
            state["md"] = {"ok": True}
            return state
        result = _locked_read_write(path, add_md)
        assert result["txt"]["ok"] is True  # preserved
        assert result["md"]["ok"] is True  # added


def test_hash_functions():
    from src.pipeline_state import _hash_file, _hash_text

    h1 = _hash_text("hello world")
    h2 = _hash_text("hello world")
    assert h1 == h2
    assert len(h1) == 8

    h3 = _hash_text("goodbye")
    assert h3 != h1

    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
        f.write("test content")
        f.flush()
        fh = _hash_file(Path(f.name))
        assert len(fh) == 8

    assert _hash_file(Path("/nonexistent")) == ""


def test_load_all_candidates_sorted(test_data_dir):
    """Candidates should be sorted by numeric ID."""
    from src.models.candidate import load_all_candidates
    candidates = load_all_candidates(test_data_dir)
    ids = [c.id for c in candidates]
    assert ids == sorted(ids)
    assert len(ids) == 4


def test_aggregate_stats(test_data_dir):
    """get_aggregate_stats scans candidate state files."""
    from src.pipeline_state import get_aggregate_stats
    stats = get_aggregate_stats()
    assert "total" in stats
    assert "stages" in stats
    assert stats["total"] >= 2  # at least the ones with state.yaml
    for stage in ["txt", "md", "enrich", "screen", "eval"]:
        assert stage in stats["stages"]
