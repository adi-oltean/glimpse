"""Step 1: Extract text from PDFs/DOCXs.

Uses an isolated Docker container (pdf-parser) for security.
Falls back to in-process extraction if Docker is unavailable.

Gets work from StateDB (not file existence checks).
"""

import logging
import subprocess
from pathlib import Path

from src.candidate_paths import cv_path, resume_txt_path, candidate_dir
from src.sanitizer import sanitize_text

logger = logging.getLogger(__name__)

DOCKER_IMAGE = "pdf-parser"


def _docker_available() -> bool:
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", DOCKER_IMAGE],
            capture_output=True, timeout=5,
        )
        return result.returncode == 0
    except Exception:
        return False


def extract_with_docker(resume_path: Path, output_path: Path) -> str:
    """Extract text using isolated Docker container.

    Returns: "ok", "empty" (image-only PDF), or "error".
    """
    import os
    try:
        result = subprocess.run(
            [
                "docker", "run", "--rm",
                "--network", "none",
                "--memory", "256m",
                "--cpus", "1",
                "--read-only",
                "--tmpfs", "/tmp:size=10m",
                # Run as the host user so the container can write to
                # the output directory (which is owned by the host user).
                "--user", f"{os.getuid()}:{os.getgid()}",
                "-v", f"{resume_path}:/input/{resume_path.name}:ro",
                "-v", f"{output_path.parent}:/output",
                DOCKER_IMAGE,
                resume_path.name,
            ],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode == 0:
            docker_output = output_path.parent / (resume_path.stem + ".txt")
            if docker_output.exists() and docker_output != output_path:
                docker_output.rename(output_path)
            if output_path.exists() and output_path.stat().st_size > 0:
                return "ok"
            # Docker succeeded but produced no text — image-only PDF
            return "empty"
        else:
            logger.warning("Docker parse failed: %s", result.stderr[:200])
            return "error"
    except subprocess.TimeoutExpired:
        logger.warning("Docker parse timed out for %s", resume_path.name)
        return "error"
    except Exception as e:
        logger.warning("Docker parse error: %s", e)
        return "error"


def extract_fallback(resume_path: Path, output_path: Path) -> bool:
    """Fallback: extract in-process."""
    from src.agents.resume_parser import extract_resume_text
    try:
        text = extract_resume_text(resume_path)
        if text:
            output_path.write_text(text)
            return True
    except Exception as e:
        logger.warning("Fallback extract failed for %s: %s", resume_path.name, e)
    return False


def batch_extract_text(limit: int | None = None, force: bool = False) -> int:
    """Extract text for candidates that need it. Gets work from StateDB."""
    from src.statedb_client import get_work, update
    from src.shutdown import should_stop, is_paused

    # Get work from StateDB
    work_ids = get_work("txt", limit=limit or 0)
    if not work_ids:
        logger.info("Text extraction: nothing to do")
        return 0

    use_docker = _docker_available()
    method = "Docker (isolated)" if use_docker else "in-process (fallback)"
    logger.info("Text extraction: %d candidates to process [%s]", len(work_ids), method)

    extracted = 0
    errors = 0

    for cid in work_ids:
        if should_stop("text_extraction"):
            logger.info("Graceful stop requested, exiting text extraction")
            break
        if is_paused("text_extraction", cid):
            logger.info("Paused at candidate %d, exiting text extraction", cid)
            break

        import time as _time
        _start = _time.time()

        # Find resume file
        resume_path = cv_path(cid)
        if not resume_path:
            update(cid, "txt", ok=False, reason="no_source")
            continue

        txt_path = resume_txt_path(cid)
        candidate_dir(cid)  # ensure dir exists

        if use_docker:
            result = extract_with_docker(resume_path, txt_path)
        else:
            ok = extract_fallback(resume_path, txt_path)
            result = "ok" if ok else "error"

        _elapsed = (_time.time() - _start) * 1000

        if result == "ok":
            if not use_docker:
                raw = txt_path.read_text()
                clean = sanitize_text(raw, source=str(cid))
                if clean != raw:
                    txt_path.write_text(clean)
            extracted += 1
            from src.pipeline_state import _hash_file
            update(cid, "txt", ok=True, hash=_hash_file(txt_path))
            from src.stage_log import log_activity
            log_activity("text_extraction", cid, duration_ms=_elapsed)
        elif result == "empty":
            # Image-only PDF: no text layer. Permanent failure (needs OCR).
            errors += 1
            update(cid, "txt", ok=False, reason="image_only_pdf")
            from src.stage_log import log_activity
            log_activity("text_extraction", cid, ok=False, duration_ms=_elapsed,
                         error="image_only_pdf")
        else:
            errors += 1
            import time as _time2
            from src.statedb_client import get_state as _get_txt_state
            _prev = (_get_txt_state(cid) or {}).get("txt") or {}
            _fc = _prev.get("fail_count", 0) + 1
            update(cid, "txt", ok=False, reason="extraction_failed",
                   fail_count=_fc, last_fail_at=_time2.time())
            from src.stage_log import log_activity
            log_activity("text_extraction", cid, ok=False, duration_ms=_elapsed,
                         error=f"extraction_failed (attempt {_fc})")

    logger.info("Text extraction: %d extracted, %d errors [%s]", extracted, errors, method)
    return extracted


if __name__ == "__main__":
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--no-docker", action="store_true", help="Force in-process extraction")
    args = parser.parse_args()

    if args.no_docker:
        DOCKER_IMAGE = "__nonexistent__"

    batch_extract_text(limit=args.limit, force=args.force)
