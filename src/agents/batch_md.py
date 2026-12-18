"""Step 2: Convert resume text to Markdown using AI.

Gets work from StateDB. Reads resume.txt, writes resume.md.
"""

import logging

from src.candidate_paths import resume_md_path, resume_txt_path
from src.agents.resume_to_md import resume_text_to_markdown

logger = logging.getLogger(__name__)


def batch_convert(limit: int | None = None, force: bool = False) -> int:
    """Convert resume text to MD. Gets work from StateDB."""
    from src.statedb_client import get_work, update
    from src.shutdown import should_stop, is_paused

    work_ids = get_work("md", limit=limit or 0)
    if not work_ids:
        logger.info("MD conversion: nothing to do")
        return 0

    logger.info("MD conversion: %d candidates to process", len(work_ids))
    converted = 0
    errors = 0

    for cid in work_ids:
        if should_stop("md_conversion"):
            logger.info("Graceful stop requested, exiting MD conversion")
            break
        if is_paused("md_conversion", cid):
            logger.info("Paused at candidate %d, exiting MD conversion", cid)
            break

        txt_path = resume_txt_path(cid)
        md_path = resume_md_path(cid)

        if not txt_path.exists():
            update(cid, "md", ok=False, reason="no_source")
            continue

        text = txt_path.read_text()
        if not text.strip():
            update(cid, "md", ok=False, reason="empty_input")
            continue

        # Detect protected/encrypted PDFs — the text extractor dumps
        # a DRM notice instead of actual content. No point sending
        # this to the LLM; mark as permanent failure.
        _lower = text[:500].lower()
        if "pdf" in _lower and ("protected" in _lower or "encrypted" in _lower or "password" in _lower):
            update(cid, "md", ok=False, reason="protected_pdf")
            from src.stage_log import log_activity
            log_activity("md_conversion", cid, ok=False, error="protected_pdf")
            logger.info("Skipping %d: protected/encrypted PDF", cid)
            continue

        import time as _time
        _start = _time.time()
        logger.info("Converting %d", cid)
        try:
            md = resume_text_to_markdown(text, candidate_id=str(cid))
            _elapsed = (_time.time() - _start) * 1000
            from src.llm import call as _llm_call
            _cost = getattr(_llm_call, 'last_cost', 0) or 0
            if md:
                md_path.write_text(md)
                converted += 1
                from src.pipeline_state import _hash_text
                update(cid, "md", ok=True, hash=_hash_text(md))
                from src.stage_log import log_activity
                log_activity("md_conversion", cid, duration_ms=_elapsed, cost=_cost)
            else:
                errors += 1
                from src.statedb_client import get_state as _get_md_state
                _prev = (_get_md_state(cid) or {}).get("md") or {}
                _fc = _prev.get("fail_count", 0) + 1
                update(cid, "md", ok=False, reason="empty_output",
                       fail_count=_fc, last_fail_at=_time.time())
                from src.stage_log import log_activity
                log_activity("md_conversion", cid, ok=False, duration_ms=_elapsed,
                             error=f"empty_output (attempt {_fc})", cost=_cost)
        except Exception as e:
            _elapsed = (_time.time() - _start) * 1000
            errors += 1
            from src.statedb_client import get_state as _get_md_state2
            _prev = (_get_md_state2(cid) or {}).get("md") or {}
            _fc = _prev.get("fail_count", 0) + 1
            update(cid, "md", ok=False, reason=str(e)[:100],
                   fail_count=_fc, last_fail_at=_time.time())
            from src.stage_log import log_activity
            log_activity("md_conversion", cid, ok=False, duration_ms=_elapsed,
                         error=f"{str(e)[:80]} (attempt {_fc})")
            logger.warning("MD conversion failed for %d: %s", cid, e)
            import anthropic as _anthropic
            if isinstance(e, (_anthropic.RateLimitError, _anthropic.AuthenticationError)):
                logger.warning("Fatal API error, stopping MD conversion")
                break

    logger.info("MD conversion: %d converted, %d errors", converted, errors)
    return converted


if __name__ == "__main__":
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    batch_convert(limit=args.limit, force=args.force)
