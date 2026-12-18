"""CI banned-word check for global eval state references (plan 18 D10).

The "no global scores or results" rule requires all eval state
must be per-crew. Code that reads `state["eval"]["ok"]` (without a crew
suffix) is a bug — the per-crew structure is `state["eval"][crew]["ok"]`.

This test fails CI if any source file under src/ uses a banned global
pattern. Frontend, tests, and docs are exempt (tests verify the rule;
docs explain the rule).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
SRC = REPO_ROOT / "src"


def _python_files() -> list[Path]:
    return [p for p in SRC.rglob("*.py")
            if "__pycache__" not in p.parts]


# Patterns that indicate a global eval state read (no per-crew sub-key).
# These are syntactic and over-conservative on purpose — false positives
# can be silenced with a `# noqa: banned-eval-ok` trailing comment on
# the offending line.

BANNED_PATTERNS = [
    # state["eval"]["ok"]  / state["eval"]["score"] / etc.
    re.compile(r"""\bstate\b\s*\[\s*['"]eval['"]\s*\]\s*\[\s*['"](?:ok|score|tier|crew_hash)['"]"""),
    re.compile(r"""\bstate\b\s*\[\s*['"]screen['"]\s*\]\s*\[\s*['"](?:ok|score|tier)['"]"""),
    re.compile(r"""\bstate\b\s*\[\s*['"]pre-screen['"]\s*\]\s*\[\s*['"](?:ok|score|tier)['"]"""),
    # .eval.ok-style chained access (less common but worth catching)
    re.compile(r"""\bstate\b\s*\.\s*eval\s*\.\s*(?:ok|score|tier|crew_hash)\b"""),
]

# Allowlist: per-crew sub-key access is fine
# state["eval"][crew_name]["ok"]   ← OK
# state["eval"]["v2-default"]["ok"] ← OK
# state["eval"][crew]["agents"]["x"]["overall_score"] ← OK


def _scan_file(path: Path) -> list[tuple[int, str]]:
    """Return (line_number, line_text) for any banned hits in the file."""
    hits: list[tuple[int, str]] = []
    try:
        text = path.read_text()
    except Exception:
        return hits
    for lineno, line in enumerate(text.splitlines(), start=1):
        if "noqa: banned-eval-ok" in line:
            continue
        for pat in BANNED_PATTERNS:
            if pat.search(line):
                hits.append((lineno, line.strip()))
                break
    return hits


def test_no_global_eval_state_reads():
    """No file under src/ may read `state["eval"]["ok"]` (or similar)
    without a crew sub-key. Per-crew access is fine.

    The intent is to prevent regression of D10 from plan 18: pre-plan-13
    code mixed global and per-crew eval state, leading to status counters
    that disagreed with the underlying data. Plan 13 made everything
    per-crew; this test guards against accidentally re-introducing the
    global-state pattern.
    """
    all_hits: list[tuple[Path, int, str]] = []
    for p in _python_files():
        for lineno, line in _scan_file(p):
            all_hits.append((p, lineno, line))

    if all_hits:
        msg = "Banned global eval state reads found:\n"
        for p, lineno, line in all_hits:
            rel = p.relative_to(REPO_ROOT)
            msg += f"  {rel}:{lineno}: {line}\n"
        msg += (
            "\nUse per-crew access: state['eval'][crew_name]['ok']\n"
            "If this is a false positive, add `# noqa: banned-eval-ok` "
            "to the line."
        )
        pytest.fail(msg)


def test_banned_word_pending_not_in_new_code():
    """The word 'pending' is banned in new code (it
    conflates several states). Existing comments and the
    `candidates_by_stage_status` backward-compat alias are exempt.

    This test catches accidental new uses by failing if any non-comment
    line uses 'pending' as a string literal.
    """
    allowed_files = {
        # state_db.py:candidates_by_stage_status accepts "pending" as a
        # backward-compat API alias and aliases it to "unprocessed".
        "src/state_db.py",
        # api/main.py reads stage_data.get("reason") which historically
        # may be "pending"; backward-compat read.
        "src/api/main.py",
        # statedb_client.py + pipeline_state.py expose the
        # `{ok, fail, pending}` aggregate dict shape as the public stats
        # API. Renaming would break the status page and external readers.
        # TODO(plan-18 followup): introduce a v2 stats API with the
        # correct vocabulary, then remove these.
        "src/statedb_client.py",
        "src/pipeline_state.py",
    }
    pat = re.compile(r"""['"]pending['"]""")
    hits: list[tuple[Path, int, str]] = []
    for p in _python_files():
        rel = str(p.relative_to(REPO_ROOT))
        if rel in allowed_files:
            continue
        try:
            text = p.read_text()
        except Exception:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue  # comment-only line
            if pat.search(line):
                hits.append((p, lineno, stripped))

    if hits:
        msg = "Banned word 'pending' found in new code:\n"
        for p, lineno, line in hits:
            rel = p.relative_to(REPO_ROOT)
            msg += f"  {rel}:{lineno}: {line}\n"
        msg += (
            "\n'pending' conflates several states. Use "
            "'unprocessed', 'blocked', 'ineligible', or 'no_source'."
        )
        pytest.fail(msg)
