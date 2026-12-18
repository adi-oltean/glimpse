"""Pipeline status — thin wrapper around StateDB.

StateDB is the single source of truth. This module just calls it.
"""

from src.statedb_client import get_status


def compute_status() -> dict:
    """Get pipeline status from StateDB. Instant (O(1) in StateDB)."""
    return get_status()
