"""Continuous consistency check. Detects and fixes stuck candidates.

Runs every 5 min as a pipeline stage. Catches:
- Zero-byte files from partial writes
- Stale .lock files
- Candidates with CV but stuck in no_source (CV arrived after initial check)
- Candidates with error states that can now be retried
- Candidates missing from pipeline state entirely
"""

import sys
sys.path.insert(0, ".")

import logging
import yaml
from pathlib import Path
from src.config import GLIMPSE_DATA_DIR
from src.candidate_paths import (
    CANDIDATES_BASE, cv_path, resume_txt_path, resume_md_path,
)
from src.pipeline_state import compute_index_hash

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)


def main():
    fixed = 0

    # 1. Remove stale .lock files
    for lock in GLIMPSE_DATA_DIR.rglob("*.lock"):
        logger.info("Removing stale lock: %s", lock)
        lock.unlink()
        fixed += 1

    if not CANDIDATES_BASE.exists():
        logger.info("Consistency check: no candidates dir")
        return

    for cdir in CANDIDATES_BASE.iterdir():
        if not cdir.is_dir():
            continue

        try:
            cid = int(cdir.name)
        except ValueError:
            continue

        # 2. Remove zero-byte files (partial writes)
        for f in cdir.iterdir():
            if f.is_file() and f.stat().st_size == 0 and f.suffix in (".yaml", ".txt", ".md"):
                logger.info("Removing empty file: %s", f)
                f.unlink()
                fixed += 1

        # Load state
        state_file = cdir / "state.yaml"
        state = {}
        if state_file.exists():
            try:
                with open(state_file) as f:
                    state = yaml.safe_load(f) or {}
            except Exception:
                pass

        changed = False
        has_cv = cv_path(cid) is not None
        has_txt = resume_txt_path(cid).exists()
        has_md = resume_md_path(cid).exists()

        # 3. Candidates genuinely without any source — mark no_source
        if not has_cv and not has_txt:
            for stage in ["txt", "md", "enrich"]:
                if state.get(stage, {}).get("reason") != "no_source":
                    state[stage] = {"ok": False, "reason": "no_source"}
                    changed = True

        # 4. CV arrived but still marked no_source — clear so stages retry
        if has_cv and state.get("txt", {}).get("reason") == "no_source":
            del state["txt"]
            changed = True
            logger.info("%d: CV now available, clearing txt no_source", cid)

        # 5. txt exists but md marked no_source — clear so md_conversion retries
        if has_txt and state.get("md", {}).get("reason") == "no_source":
            del state["md"]
            changed = True
            logger.info("%d: txt now available, clearing md no_source", cid)

        # 6. txt exists but enrich marked no_source — clear
        if has_txt and state.get("enrich", {}).get("reason") == "no_source":
            del state["enrich"]
            changed = True
            logger.info("%d: txt now available, clearing enrich no_source", cid)

        # 7. txt exists but md failed with error — clear for retry
        if has_txt and not has_md:
            md_state = state.get("md", {})
            if md_state.get("ok") is False and md_state.get("reason") not in ("no_source", None):
                del state["md"]
                changed = True
                logger.info("%d: clearing md error '%s' for retry", cid, md_state.get("reason"))

        # 8. txt extraction failed but CV exists — clear for retry
        if has_cv and not has_txt:
            txt_state = state.get("txt", {})
            if txt_state.get("ok") is False and txt_state.get("reason") not in ("no_source", None):
                del state["txt"]
                changed = True
                logger.info("%d: clearing txt error '%s' for retry", cid, txt_state.get("reason"))

        # Recompute index_hash if state changed
        if changed:
            state["index_hash"] = compute_index_hash(state)
            with open(state_file, "w") as f:
                yaml.dump(state, f, default_flow_style=False, sort_keys=False)
            fixed += 1

    if fixed:
        logger.info("Consistency check: fixed %d issues", fixed)
    else:
        logger.info("Consistency check: clean")


if __name__ == "__main__":
    main()
