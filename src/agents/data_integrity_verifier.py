"""Daily data integrity verifier — plan 18 P7 / F8 / R2.

Walks every candidate's `state.yaml` and checks that the per-agent
`input_hash` pointer it stores actually corresponds to a backing file in
the per-run object store at
`evaluations/{crew}/{agent}/{input_hash}.yaml`. Reports drift; never
auto-fixes.

Phase 1 (this commit): only verifies `state.yaml` agent pointers vs the
object store layout introduced in plan 18 P2. Phase 2 (separate
follow-up): extend to msgpack caches, Typesense, scatter, rankings.

Output: a JSONL log file at
`logs/data_integrity/{date}.jsonl`, one line per drift entry, plus a
summary count for the status page banner. Never writes to candidate
state, never modifies any object file.

Run as a stand-alone module:

    python -m src.agents.data_integrity_verifier --crew=v2-default

Or as a pipeline stage (added to `scripts/run_pipeline.py` in this commit
with a daily interval).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.candidate_paths import state_path
from src.eval_object_store import agent_run_path, is_run_done

logger = logging.getLogger(__name__)


@dataclass
class DriftEntry:
    """One detected inconsistency between state.yaml and the object store."""
    candidate_id: int
    crew: str
    agent: str
    kind: str  # "missing_file" | "input_hash_absent" | "stale_input_hash"
    stored_input_hash: str | None = None
    expected_input_hash: str | None = None
    note: str = ""


@dataclass
class VerificationReport:
    candidates_scanned: int = 0
    candidates_with_drift: int = 0
    drift_entries: list[DriftEntry] = field(default_factory=list)

    @property
    def drift_count(self) -> int:
        return len(self.drift_entries)


def verify_candidate(candidate_id: int, crew_name: str,
                     state: dict | None = None,
                     evaluations_root: str | None = None) -> list[DriftEntry]:
    """Verify one candidate's eval pointers vs the object store.

    Returns a list of `DriftEntry`s — empty if everything is consistent.
    Pure read-only function; never writes.

    The `evaluations_root` parameter is reserved for future use (right now
    we always derive paths via `agent_run_path` which uses
    `candidate_paths.CANDIDATES_BASE`). It's accepted so the test can
    pass a temp dir without monkey-patching.
    """
    drifts: list[DriftEntry] = []

    if state is None:
        sp = state_path(candidate_id)
        if not sp.exists():
            return drifts
        try:
            with sp.open() as f:
                state = yaml.safe_load(f) or {}
        except Exception as e:
            logger.warning("Failed to read state for %d: %s", candidate_id, e)
            return drifts

    crew_block = (state.get("eval", {}) or {}).get(crew_name, {}) or {}
    agents = crew_block.get("agents", {}) or {}

    for agent_name, prov in agents.items():
        if not isinstance(prov, dict):
            continue
        stored_input_hash = prov.get("input_hash")
        if not stored_input_hash:
            # Plan 18 backward-compat: legacy entries without an
            # input_hash field aren't drift — they're pre-F1 data.
            # Skip silently.
            continue
        # Check that a backing object file exists at the expected path
        if not is_run_done(candidate_id, crew_name, agent_name, stored_input_hash):
            drifts.append(DriftEntry(
                candidate_id=candidate_id,
                crew=crew_name,
                agent=agent_name,
                kind="missing_file",
                stored_input_hash=stored_input_hash,
                note=(
                    f"state.yaml says agent {agent_name!r} ran with "
                    f"input_hash={stored_input_hash}, but no file at "
                    f"{agent_run_path(candidate_id, crew_name, agent_name, stored_input_hash)}"
                ),
            ))

    return drifts


def verify_all(crew_name: str = "v2-default") -> VerificationReport:
    """Walk every candidate and produce a report.

    Phase-1 scope: state.yaml `input_hash` pointers vs object store
    files. No msgpack/Typesense checks yet.
    """
    from src.candidate_paths import CANDIDATES_BASE

    report = VerificationReport()
    if not CANDIDATES_BASE.exists():
        return report

    for cdir in sorted(CANDIDATES_BASE.iterdir()):
        if not cdir.is_dir():
            continue
        try:
            cid = int(cdir.name)
        except ValueError:
            continue
        sp = cdir / "state.yaml"
        if not sp.exists():
            continue
        try:
            with sp.open() as f:
                state = yaml.safe_load(f) or {}
        except Exception:
            continue

        report.candidates_scanned += 1
        cand_drifts = verify_candidate(cid, crew_name, state=state)
        if cand_drifts:
            report.candidates_with_drift += 1
            report.drift_entries.extend(cand_drifts)

    return report


def write_report_log(report: VerificationReport,
                     log_path: Path | None = None) -> Path:
    """Append the report to today's data_integrity log."""
    if log_path is None:
        from src.config import LOGS_DIR
        log_dir = LOGS_DIR / "data_integrity"
        log_dir.mkdir(parents=True, exist_ok=True)
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        log_path = log_dir / f"{date}.jsonl"

    log_path.parent.mkdir(parents=True, exist_ok=True)
    summary = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "kind": "summary",
        "candidates_scanned": report.candidates_scanned,
        "candidates_with_drift": report.candidates_with_drift,
        "drift_count": report.drift_count,
    }
    with log_path.open("a") as f:
        f.write(json.dumps(summary) + "\n")
        for d in report.drift_entries:
            entry = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "kind": d.kind,
                "candidate_id": d.candidate_id,
                "crew": d.crew,
                "agent": d.agent,
                "stored_input_hash": d.stored_input_hash,
                "expected_input_hash": d.expected_input_hash,
                "note": d.note,
            }
            f.write(json.dumps(entry) + "\n")
    return log_path


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--crew", default="v2-default",
                   help="Which crew to verify (default: v2-default)")
    p.add_argument("--no-log", action="store_true",
                   help="Don't write to logs/data_integrity/")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s: %(message)s")
    logger.info("data_integrity_verifier: scanning crew=%s", args.crew)
    report = verify_all(args.crew)
    logger.info(
        "data_integrity_verifier: scanned=%d with_drift=%d total_drifts=%d",
        report.candidates_scanned,
        report.candidates_with_drift,
        report.drift_count,
    )
    if not args.no_log:
        log_path = write_report_log(report)
        logger.info("data_integrity_verifier: report → %s", log_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
