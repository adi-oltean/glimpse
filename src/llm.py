"""LLM client wrapper with usage tracking.

Replaces Claude Code CLI subprocess calls with direct Anthropic API.
Logs all usage (tokens, cost, latency) to logs/usage/.
"""

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import anthropic
from dotenv import load_dotenv

from src.config import DEMO_MODE, LOGS_DIR, PROJECT_ROOT

logger = logging.getLogger(__name__)

USAGE_DIR = LOGS_DIR / "usage"
DAILY_LOG = None  # lazily initialized

# Pricing per million tokens (March 2026)
PRICING = {
    "claude-opus-4-20250514": {"input": 15.0, "output": 75.0},
    "claude-sonnet-4-20250514": {"input": 3.0, "output": 15.0},
    "claude-haiku-4-5-20251001": {"input": 1.0, "output": 5.0},
}

DEFAULT_MODEL = "claude-opus-4-20250514"

# Anthropic emits "refusal" as stop_reason when the model declines to
# answer (typically with 0 content blocks). Retrying the same model
# with the same content is pointless — refusal is deterministic. Use
# the call_parallel `fallback_model` mechanism instead.
REFUSAL_STOP_REASONS = {"refusal"}

# Per-step model defaults (can be overridden)
STEP_MODELS = {
    "md_conversion": "claude-sonnet-4-20250514",
    "enrichment": "claude-sonnet-4-20250514",
    "evaluation": "claude-sonnet-4-20250514",
    "preference_learning": "claude-opus-4-20250514",
}

OPUS = "claude-opus-4-20250514"
SONNET = "claude-sonnet-4-20250514"


def get_model_for_candidate(step: str, candidate_id: int | str) -> str:
    """Get the model for a specific candidate + step.

    Checks glimpse-data/.model_overrides.yaml for per-candidate or per-tier overrides.
    Format:
        candidates:
          1004: opus     # specific candidate
        tiers:
          top: opus             # all top-tier candidates
        steps:
          evaluation: opus      # override default for a step

    Falls back to STEP_MODELS default.
    """
    from src.config import GLIMPSE_DATA_DIR
    override_path = GLIMPSE_DATA_DIR / ".model_overrides.yaml"

    model_map = {"opus": OPUS, "sonnet": SONNET}

    if override_path.exists():
        try:
            import yaml
            with open(override_path) as f:
                overrides = yaml.safe_load(f) or {}

            # Per-candidate override (highest priority)
            cid = int(candidate_id) if candidate_id else 0
            candidates = overrides.get("candidates", {})
            if cid and cid in candidates:
                return model_map.get(candidates[cid], candidates[cid])

            # Per-step override
            steps = overrides.get("steps", {})
            if step in steps:
                return model_map.get(steps[step], steps[step])
        except Exception:
            pass

    return STEP_MODELS.get(step, DEFAULT_MODEL)

# Backend: "cli" (free, uses Max subscription) or "api" (paid, uses ANTHROPIC_API_KEY)
BACKEND = "api"  # "cli" (free Max sub) or "api" (paid ANTHROPIC_API_KEY)

# Session totals
_session_stats = {
    "calls": 0,
    "input_tokens": 0,
    "output_tokens": 0,
    "estimated_cost": 0.0,
    "errors": 0,
}


def _get_client() -> anthropic.Anthropic:
    if DEMO_MODE:
        raise RuntimeError("Live model calls are disabled in the demo")
    load_dotenv(PROJECT_ROOT / ".env")
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise ValueError("ANTHROPIC_API_KEY not set in .env")
    return anthropic.Anthropic(api_key=api_key)


def _estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    prices = PRICING.get(model, PRICING[DEFAULT_MODEL])
    return (input_tokens * prices["input"] + output_tokens * prices["output"]) / 1_000_000


_cli_warning_sent = False

def _call_cli(prompt: str, model: str, step: str, candidate_id: str) -> str:
    """Call Claude Code CLI (free, uses Max subscription).
    WARNING: If Max quota exhausted, extra usage is billed at API rates
    but with ~50K token overhead per call.
    """
    global _cli_warning_sent
    if not _cli_warning_sent:
        _cli_warning_sent = True
        logger.warning("Using CLI backend — if Max quota exhausted, extra usage has 50K token overhead per call")
        try:
            from src.slack_notify import notify_cli_extra_usage_warning
            notify_cli_extra_usage_warning()
        except Exception:
            pass

    import subprocess

    start = time.time()
    try:
        cmd = ["claude", "-p", "-", "--output-format", "text"]
        if model:
            cmd.extend(["--model", model])
        result = subprocess.run(
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        _session_stats["errors"] += 1
        _log_usage({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "model": "cli", "step": step, "candidate_id": candidate_id,
            "error": "TIMEOUT",
        })
        raise RuntimeError("Claude Code CLI timed out after 120s")

    elapsed_ms = (time.time() - start) * 1000

    if result.returncode != 0:
        _session_stats["errors"] += 1
        _log_usage({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "model": "cli", "step": step, "candidate_id": candidate_id,
            "error": f"EXIT_{result.returncode}: {result.stderr[:200]}",
        })
        raise RuntimeError(f"Claude Code exited with code {result.returncode}")

    _session_stats["calls"] += 1
    _log_usage({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "model": "cli",
        "step": step,
        "candidate_id": candidate_id,
        "estimated_cost_usd": 0,
        "latency_ms": round(elapsed_ms),
    })

    if _session_stats["calls"] % 50 == 0:
        logger.info("CLI usage: %d calls", _session_stats["calls"])

    return result.stdout


def _log_usage(entry: dict) -> None:
    """Append usage entry to daily log file."""
    USAGE_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    log_path = USAGE_DIR / f"{today}.jsonl"

    with open(log_path, "a") as f:
        f.write(json.dumps(entry) + "\n")


def call_parallel(prompts: list[dict], max_workers: int = 4) -> list[dict]:
    """Call multiple prompts in parallel with optional refusal fallback.

    Each item: {prompt, model, step, candidate_id, [fallback_model]}.

    If `fallback_model` is set and the primary call returns
    `stop_reason: refusal`, the function calls the fallback model ONCE
    with the same prompt. No further retries — refusal is deterministic
    for identical content.

    Returns list (same order as input) of:
        {text: str, model_used: str, refused_by: list[str]}

    - On normal success: `refused_by=[]`, `model_used=primary`.
    - On fallback success: `refused_by=[primary]`, `model_used=fallback`.
    - On both refuse: `text=""`, `refused_by=[primary, fallback]`.
    - On other exceptions: `text=""`, `refused_by=[]`, plus the
      exception is logged. The caller can still distinguish "refused"
      from "errored" by inspecting `refused_by`.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    results: list[dict] = [{} for _ in prompts]

    def do_call(idx, item):
        primary = item.get("model")
        fallback = item.get("fallback_model")
        refused_by: list[str] = []
        text = call(
            prompt=item["prompt"],
            model=primary,
            step=item.get("step", ""),
            candidate_id=item.get("candidate_id", ""),
        )
        last_stop = getattr(call, "last_stop_reason", None)
        if last_stop in REFUSAL_STOP_REASONS and fallback and fallback != primary:
            refused_by.append(primary or call.last_model)
            logger.warning(
                "Primary model %s refused candidate %s step=%s; trying fallback %s",
                primary, item.get("candidate_id"), item.get("step"), fallback,
            )
            text = call(
                prompt=item["prompt"],
                model=fallback,
                step=item.get("step", ""),
                candidate_id=item.get("candidate_id", ""),
            )
            last_stop = getattr(call, "last_stop_reason", None)
            if last_stop in REFUSAL_STOP_REASONS:
                refused_by.append(fallback)
                return idx, {"text": "", "model_used": fallback, "refused_by": refused_by}
        return idx, {"text": text, "model_used": call.last_model, "refused_by": refused_by}

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(do_call, i, p): i for i, p in enumerate(prompts)}
        for future in as_completed(futures):
            try:
                idx, payload = future.result()
                results[idx] = payload
            except Exception as e:
                idx = futures[future]
                logger.error("Parallel call %d failed: %s", idx, e)
                results[idx] = {"text": "", "model_used": "", "refused_by": []}

    return results


def call(
    prompt: str,
    model: str | None = None,
    max_tokens: int = 4096,
    system: str = "",
    step: str = "",
    candidate_id: str = "",
) -> str:
    """Call the Anthropic API and return the response text.

    Model is auto-selected by step if not specified.

    Args:
        prompt: The user message
        model: Model ID
        max_tokens: Max output tokens
        system: System prompt
        step: Pipeline step name (for logging)
        candidate_id: For logging

    Returns:
        Response text
    """
    if model is None:
        model = get_model_for_candidate(step, candidate_id) if candidate_id else STEP_MODELS.get(step, DEFAULT_MODEL)

    if BACKEND == "cli":
        if DEMO_MODE:
            raise RuntimeError("Live model calls are disabled in the demo")
        return _call_cli(prompt, model, step, candidate_id)

    client = _get_client()

    messages = [{"role": "user", "content": prompt}]

    start = time.time()
    try:
        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system if system else anthropic.NOT_GIVEN,
            messages=messages,
        )
    except anthropic.RateLimitError as e:
        _session_stats["errors"] += 1
        _log_usage({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "model": model, "step": step, "candidate_id": candidate_id,
            "error": f"RATE_LIMIT: {e}",
        })
        logger.error("RATE LIMITED — sleeping 60s: %s", e)
        try:
            from src.slack_notify import notify_rate_limit
            notify_rate_limit()
        except Exception:
            pass
        time.sleep(60)
        raise
    except anthropic.AuthenticationError as e:
        _session_stats["errors"] += 1
        _log_usage({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "model": model, "step": step, "candidate_id": candidate_id,
            "error": f"AUTH_ERROR: {e}",
        })
        logger.error("AUTH ERROR — check API key and credits: %s", e)
        try:
            from src.slack_notify import notify_auth_error
            notify_auth_error()
        except Exception:
            pass
        raise
    except anthropic.BadRequestError as e:
        _session_stats["errors"] += 1
        _log_usage({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "model": model, "step": step, "candidate_id": candidate_id,
            "error": f"BAD_REQUEST: {e}",
        })
        logger.error("BAD REQUEST: %s", e)
        raise
    except Exception as e:
        _session_stats["errors"] += 1
        _log_usage({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "model": model, "step": step, "candidate_id": candidate_id,
            "error": str(e),
        })
        raise

    elapsed_ms = (time.time() - start) * 1000
    input_tokens = response.usage.input_tokens
    output_tokens = response.usage.output_tokens
    cost = _estimate_cost(model, input_tokens, output_tokens)

    # Update session stats
    _session_stats["calls"] += 1
    _session_stats["input_tokens"] += input_tokens
    _session_stats["output_tokens"] += output_tokens
    _session_stats["estimated_cost"] += cost

    # Log to file. Include stop_reason so refusals are auditable from
    # the cost log without re-calling the API. Anthropic emits
    # "refusal" deterministically for the same content — repeated
    # refused calls can raise abuse flags.
    _usage_entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "model": model,
        "step": step,
        "candidate_id": candidate_id,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "estimated_cost_usd": round(cost, 6),
        "latency_ms": round(elapsed_ms),
        "stop_reason": response.stop_reason,
    }
    if response.stop_reason in REFUSAL_STOP_REASONS:
        _usage_entry["refused"] = True
        logger.warning(
            "REFUSED by %s step=%s candidate=%s (will NOT retry same content+model)",
            model, step, candidate_id,
        )
    _log_usage(_usage_entry)

    if _session_stats["calls"] % 50 == 0:
        logger.info(
            "LLM usage: %d calls, %d in/%d out tokens, ~$%.2f total",
            _session_stats["calls"],
            _session_stats["input_tokens"],
            _session_stats["output_tokens"],
            _session_stats["estimated_cost"],
        )

    # Check credit usage thresholds and notify via Slack (every 50 calls)
    if _session_stats["calls"] % 50 == 0:
        try:
            from src.slack_notify import notify_credit_alert
            notify_credit_alert(_session_stats["estimated_cost"])
        except Exception:
            pass

    # Store last call metadata for callers to retrieve
    call.last_cost = cost
    call.last_model = model
    call.last_stop_reason = response.stop_reason

    # Extract text from response
    text = ""
    for block in response.content:
        if block.type == "text":
            text += block.text

    return text


def get_session_stats() -> dict:
    return dict(_session_stats)


def get_daily_summary(date: str | None = None) -> dict:
    """Get usage summary for a given date (default: today)."""
    if date is None:
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    log_path = USAGE_DIR / f"{date}.jsonl"
    if not log_path.exists():
        return {"date": date, "calls": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0}

    calls = 0
    input_tokens = 0
    output_tokens = 0
    cost = 0.0
    errors = 0
    by_step = {}

    with open(log_path) as f:
        for line in f:
            entry = json.loads(line)
            if "error" in entry:
                errors += 1
                continue
            calls += 1
            input_tokens += entry.get("input_tokens", 0)
            output_tokens += entry.get("output_tokens", 0)
            cost += entry.get("estimated_cost_usd", 0)

            step = entry.get("step", "unknown")
            if step not in by_step:
                by_step[step] = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost": 0.0}
            by_step[step]["calls"] += 1
            by_step[step]["input_tokens"] += entry.get("input_tokens", 0)
            by_step[step]["output_tokens"] += entry.get("output_tokens", 0)
            by_step[step]["cost"] += entry.get("estimated_cost_usd", 0)

    return {
        "date": date,
        "calls": calls,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "estimated_cost_usd": round(cost, 4),
        "errors": errors,
        "by_step": by_step,
    }
