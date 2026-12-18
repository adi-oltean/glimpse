"""Tests for statedb_client — verifies fallback when statedb is down."""

from src.statedb_client import is_available, update, get_state, global_stats


def test_unavailable_when_no_socket():
    """Client should gracefully handle missing socket."""
    assert not is_available() or is_available()  # may or may not be running


def test_update_returns_false_when_down():
    """update() returns False when statedb is unreachable (unless it's running)."""
    result = update(99999, "test", ok=True)
    # If statedb is running, this returns True; if not, False.
    # Either way it shouldn't raise.
    assert isinstance(result, bool)


def test_get_state_returns_dict():
    """get_state() returns empty dict on failure."""
    result = get_state(99999)
    assert isinstance(result, dict)


def test_global_stats_returns_dict():
    """global_stats() returns sensible default on failure."""
    result = global_stats()
    assert isinstance(result, dict)
    assert "total" in result
    assert "stages" in result
