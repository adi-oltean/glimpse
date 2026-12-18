"""Deep coverage for `with_profile_lock` and atomic `save_candidate_yaml`
(plan 18 P5 / F6).

Verifies:
- Atomic write-then-rename: no truncated file on crash
- The .profile.lock sibling file is created on first lock acquisition
- Two threads contending for the same candidate's lock serialize
- Two different candidates' locks don't block each other
- A reader during a writer's lock window sees the OLD content (atomic)
- The lock release happens even if the body raises
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
import yaml

from src.candidate_paths import (
    profile_path,
    profile_lock_path,
    with_profile_lock,
)
from src.models.candidate import Candidate, save_candidate_yaml, load_candidate_yaml


CID = 9001


def _candidate(name: str = "Test User") -> Candidate:
    return Candidate(
        id=CID,
        first_name=name.split()[0],
        last_name=name.split()[-1],
        email=f"test{CID}@example.invalid",
        applications=[],
        attachments=[],
        tags=[],
        skills=[],
        schools=[],
        companies=[],
        status="active",
    )


@pytest.fixture
def candidates_root(tmp_path, monkeypatch):
    """Patch CANDIDATES_BASE so all profile operations land in a temp dir."""
    import src.candidate_paths as cp
    monkeypatch.setattr(cp, "CANDIDATES_BASE", tmp_path / "candidates")
    (tmp_path / "candidates" / str(CID)).mkdir(parents=True, exist_ok=True)
    return tmp_path / "candidates"


# ---- atomic write-then-rename ----------------------------------------------


def test_save_candidate_yaml_atomic(candidates_root):
    cand = _candidate("Atomic User")
    pp = profile_path(CID)
    save_candidate_yaml(cand, pp)
    assert pp.exists()
    # No leftover .tmp file
    tmp = pp.with_suffix(pp.suffix + ".tmp")
    assert not tmp.exists()


def test_save_candidate_yaml_overwrites_existing(candidates_root):
    """Subsequent saves overwrite the previous file atomically."""
    pp = profile_path(CID)
    save_candidate_yaml(_candidate("First Name"), pp)
    save_candidate_yaml(_candidate("Second Name"), pp)
    loaded = load_candidate_yaml(pp)
    assert loaded.first_name == "Second"


def test_save_candidate_yaml_round_trip(candidates_root):
    pp = profile_path(CID)
    cand = _candidate("Round Trip")
    cand.tags = ["intern", "promising"]
    save_candidate_yaml(cand, pp)
    loaded = load_candidate_yaml(pp)
    assert loaded.tags == ["intern", "promising"]


def test_save_to_nested_path_creates_dirs(candidates_root, tmp_path):
    """save_candidate_yaml creates parent directories as needed."""
    pp = tmp_path / "nested" / "deep" / "profile.yaml"
    save_candidate_yaml(_candidate("Nested"), pp)
    assert pp.exists()


# ---- with_profile_lock semantics -------------------------------------------


def test_lock_file_created_lazily(candidates_root):
    """The lock file doesn't exist until first acquisition."""
    lock = profile_lock_path(CID)
    assert not lock.exists()
    with with_profile_lock(CID):
        pass
    assert lock.exists()


def test_lock_persists_across_acquisitions(candidates_root):
    """The lock file is reused on subsequent acquisitions."""
    with with_profile_lock(CID):
        pass
    lock = profile_lock_path(CID)
    mtime_1 = lock.stat().st_mtime
    time.sleep(0.01)
    with with_profile_lock(CID):
        pass
    # File still exists (we don't delete on release)
    assert lock.exists()


def test_lock_released_on_normal_exit(candidates_root):
    """After exiting the context manager, another acquisition succeeds."""
    with with_profile_lock(CID):
        pass
    # If the lock weren't released, this would deadlock; with timeout
    # via signal it would be hard. Just verify it returns quickly.
    start = time.time()
    with with_profile_lock(CID):
        pass
    assert time.time() - start < 1.0


def test_lock_released_on_exception(candidates_root):
    """The lock is released even if the body raises."""
    with pytest.raises(RuntimeError, match="boom"):
        with with_profile_lock(CID):
            raise RuntimeError("boom")
    # Should be able to acquire again immediately
    start = time.time()
    with with_profile_lock(CID):
        pass
    assert time.time() - start < 1.0


# ---- concurrent locking ----------------------------------------------------


def test_two_threads_serialize_on_same_candidate(candidates_root):
    """Two threads contending for the same candidate's lock serialize.
    The total wall-clock time is approximately the sum of the body times,
    not the max."""
    body_duration = 0.1
    timings: list[tuple[str, float]] = []

    def worker(name: str) -> None:
        with with_profile_lock(CID):
            timings.append((name, time.time()))
            time.sleep(body_duration)

    t1 = threading.Thread(target=worker, args=("a",))
    t2 = threading.Thread(target=worker, args=("b",))

    start = time.time()
    t1.start(); t2.start()
    t1.join(); t2.join()
    elapsed = time.time() - start

    # If they serialized: elapsed ~= 2 * body_duration
    # If they ran in parallel (unlocked): elapsed ~= body_duration
    assert elapsed >= 1.5 * body_duration, (
        f"Expected serialization (~{2*body_duration:.2f}s), got {elapsed:.2f}s"
    )

    # Both threads got into their critical section
    assert len(timings) == 2
    # Their entry timestamps differ by at least body_duration (because
    # the second thread had to wait)
    timings.sort(key=lambda x: x[1])
    gap = timings[1][1] - timings[0][1]
    assert gap >= 0.9 * body_duration


def test_two_candidates_locks_independent(candidates_root):
    """Locks on different candidates do NOT block each other."""
    body_duration = 0.1
    cid_a = 1001
    cid_b = 2002
    (candidates_root / str(cid_a)).mkdir(parents=True, exist_ok=True)
    (candidates_root / str(cid_b)).mkdir(parents=True, exist_ok=True)

    def worker(cid: int) -> None:
        with with_profile_lock(cid):
            time.sleep(body_duration)

    t1 = threading.Thread(target=worker, args=(cid_a,))
    t2 = threading.Thread(target=worker, args=(cid_b,))

    start = time.time()
    t1.start(); t2.start()
    t1.join(); t2.join()
    elapsed = time.time() - start

    # If independent: elapsed ~= body_duration (parallel)
    # If they incorrectly shared a lock: elapsed ~= 2 * body_duration
    assert elapsed < 1.6 * body_duration, (
        f"Expected parallel (~{body_duration:.2f}s), got {elapsed:.2f}s"
    )


def test_concurrent_tag_appends_no_lost_writes(candidates_root):
    """The classic race: two writers each load → modify → save with the
    lock; both modifications must be present in the final file."""
    pp = profile_path(CID)
    cand = _candidate("Race User")
    save_candidate_yaml(cand, pp)

    def worker(tag: str) -> None:
        with with_profile_lock(CID):
            c = load_candidate_yaml(pp)
            c.tags.append(tag)
            save_candidate_yaml(c, pp)

    t1 = threading.Thread(target=worker, args=("intern",))
    t2 = threading.Thread(target=worker, args=("senior",))
    t1.start(); t2.start()
    t1.join(); t2.join()

    final = load_candidate_yaml(pp)
    assert set(final.tags) == {"intern", "senior"}


# ---- atomic write under contention -----------------------------------------


def test_no_truncated_file_visible_to_concurrent_reader(candidates_root):
    """A reader during a writer's lock window must see either the OLD
    content or the NEW content — never a truncated state."""
    pp = profile_path(CID)
    save_candidate_yaml(_candidate("Original"), pp)

    seen: list[str] = []
    error: list[Exception] = []

    def writer() -> None:
        for _ in range(20):
            with with_profile_lock(CID):
                c = load_candidate_yaml(pp)
                c.first_name = "Writer"
                save_candidate_yaml(c, pp)

    def reader() -> None:
        for _ in range(20):
            try:
                # Reader does NOT take the lock — atomicity must come
                # from write-then-rename
                content = pp.read_text()
                # Parse to verify it's valid YAML
                data = yaml.safe_load(content)
                seen.append(data.get("first_name", ""))
            except Exception as e:
                error.append(e)

    tw = threading.Thread(target=writer)
    tr = threading.Thread(target=reader)
    tw.start(); tr.start()
    tw.join(); tr.join()

    assert not error, f"Reader saw an unparseable file: {error}"
    # The reader saw at least one valid value
    assert seen
    # All values are either "Original" or "Writer", never partial
    assert all(s in ("Original", "Writer") for s in seen)
