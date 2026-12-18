"""Tests to ensure no pipeline stage silently truncates resume content.

Every stage that processes resume text must handle resumes up to 100K chars
without data loss. These tests catch truncation bugs like the 10K limit
that silently cut off education/certification sections for 75 candidates.
"""

import textwrap

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_long_resume(chars: int) -> str:
    """Generate a realistic long resume of exactly `chars` characters.

    Includes sections that appear late in a resume (Education, Certifications)
    so truncation is detectable by checking for their presence.
    """
    header = "John Doe\nSenior Software Engineer\n\n"
    experience = "## Experience\n\n"
    for i in range(50):
        experience += (
            f"### Software Engineer at Company{i}\n"
            f"Jan 20{10+i%15} - Dec 20{11+i%15}\n"
            f"- Built distributed systems handling 10M requests/day\n"
            f"- Led team of {3+i} engineers across 3 time zones\n"
            f"- Reduced latency by {10+i}% through caching optimization\n\n"
        )

    # These late sections MUST survive — they're what truncation destroys
    education = (
        "## Education\n\n"
        "### PhD Computer Science — Sample University (2010)\n"
        "### MS Computer Science — MIT (2007)\n"
        "### BS Mathematics — Caltech (2005)\n\n"
    )
    certifications = (
        "## Certifications\n\n"
        "- AWS Solutions Architect Professional\n"
        "- Google Cloud Professional Data Engineer\n"
        "- Certified Kubernetes Administrator (CKA)\n"
        "- UNIQUE_CERT_MARKER_END_OF_RESUME\n"
    )

    body = header + experience + education + certifications

    # Pad or trim to exact size
    if len(body) < chars:
        # Insert padding in the experience section (middle of resume)
        padding_needed = chars - len(body)
        padding = ("- Additional responsibility details for this role\n" *
                   (padding_needed // 50 + 1))[:padding_needed]
        body = header + experience + padding + education + certifications
    return body[:chars]


LONG_RESUME_15K = _make_long_resume(15_000)
LONG_RESUME_50K = _make_long_resume(50_000)
LONG_RESUME_80K = _make_long_resume(80_000)
LONG_RESUME_99K = _make_long_resume(99_000)

# Verify test helper produces correct sizes
assert abs(len(LONG_RESUME_15K) - 15_000) <= 1
assert abs(len(LONG_RESUME_50K) - 50_000) <= 1


# ---------------------------------------------------------------------------
# 1. sanitizer.py — MAX_TEXT_LENGTH must be >= 100K
# ---------------------------------------------------------------------------

class TestSanitizerLimits:
    def test_max_text_length_is_100k(self):
        from src.sanitizer import MAX_TEXT_LENGTH
        assert MAX_TEXT_LENGTH >= 100_000, (
            f"MAX_TEXT_LENGTH is {MAX_TEXT_LENGTH}, must be >= 100K"
        )

    def test_sanitize_preserves_full_resume_15k(self):
        from src.sanitizer import sanitize_text
        result = sanitize_text(LONG_RESUME_15K, source="test")
        assert "UNIQUE_CERT_MARKER_END_OF_RESUME" in result

    def test_sanitize_preserves_full_resume_50k(self):
        from src.sanitizer import sanitize_text
        result = sanitize_text(LONG_RESUME_50K, source="test")
        assert "UNIQUE_CERT_MARKER_END_OF_RESUME" in result

    def test_sanitize_preserves_full_resume_80k(self):
        from src.sanitizer import sanitize_text
        result = sanitize_text(LONG_RESUME_80K, source="test")
        assert "UNIQUE_CERT_MARKER_END_OF_RESUME" in result

    def test_sanitize_preserves_full_resume_99k(self):
        from src.sanitizer import sanitize_text
        result = sanitize_text(LONG_RESUME_99K, source="test")
        assert "UNIQUE_CERT_MARKER_END_OF_RESUME" in result

    def test_sanitize_length_within_limit(self):
        """Sanitized text should not exceed MAX_TEXT_LENGTH."""
        from src.sanitizer import sanitize_text, MAX_TEXT_LENGTH
        huge = "a" * 150_000
        result = sanitize_text(huge, source="test")
        assert len(result) <= MAX_TEXT_LENGTH


# ---------------------------------------------------------------------------
# 2. runner.py — _sanitize_resume_text limit must be >= 100K
# ---------------------------------------------------------------------------

class TestRunnerSanitization:
    def test_sanitize_resume_preserves_15k(self):
        from src.agents.runner import _sanitize_resume_text
        result = _sanitize_resume_text(LONG_RESUME_15K, candidate_id=0)
        assert "UNIQUE_CERT_MARKER_END_OF_RESUME" in result

    def test_sanitize_resume_preserves_50k(self):
        from src.agents.runner import _sanitize_resume_text
        result = _sanitize_resume_text(LONG_RESUME_50K, candidate_id=0)
        assert "UNIQUE_CERT_MARKER_END_OF_RESUME" in result

    def test_sanitize_resume_preserves_80k(self):
        from src.agents.runner import _sanitize_resume_text
        result = _sanitize_resume_text(LONG_RESUME_80K, candidate_id=0)
        assert "UNIQUE_CERT_MARKER_END_OF_RESUME" in result

    def test_sanitize_resume_preserves_99k(self):
        from src.agents.runner import _sanitize_resume_text
        result = _sanitize_resume_text(LONG_RESUME_99K, candidate_id=0)
        assert "UNIQUE_CERT_MARKER_END_OF_RESUME" in result

    def test_sanitize_resume_limit_constant(self):
        """The hard-coded slice must be >= 100K."""
        import ast
        from pathlib import Path
        source = Path("src/agents/runner.py").read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_sanitize_resume_text":
                # Find slice operations in the function body
                for child in ast.walk(node):
                    if isinstance(child, ast.Subscript) and isinstance(child.slice, ast.Slice):
                        upper = child.slice.upper
                        if isinstance(upper, ast.Constant) and isinstance(upper.value, int):
                            assert upper.value >= 100_000, (
                                f"_sanitize_resume_text slices at {upper.value}, "
                                f"must be >= 100K (line {child.lineno})"
                            )


# ---------------------------------------------------------------------------
# 3. resume_to_md.py — MD conversion input must not be truncated
# ---------------------------------------------------------------------------

class TestMdConversionLimits:
    def test_prompt_slice_is_100k(self):
        """The resume_text[:N] in resume_to_md.py must have N >= 100K."""
        import ast
        from pathlib import Path
        source = Path("src/agents/resume_to_md.py").read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
                upper = node.slice.upper
                if isinstance(upper, ast.Constant) and isinstance(upper.value, int):
                    if upper.value > 1000:  # only check meaningful text limits
                        assert upper.value >= 100_000, (
                            f"resume_to_md.py slices resume_text at {upper.value}, "
                            f"must be >= 100K (line {node.lineno})"
                        )


# ---------------------------------------------------------------------------
# 4. enrich.py — enrichment input must not be truncated
# ---------------------------------------------------------------------------

class TestEnrichmentLimits:
    def test_prompt_slice_is_100k(self):
        """The resume_text[:N] in enrich.py must have N >= 100K."""
        import ast
        from pathlib import Path
        source = Path("src/agents/enrich.py").read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
                upper = node.slice.upper
                if isinstance(upper, ast.Constant) and isinstance(upper.value, int):
                    if upper.value > 1000:
                        assert upper.value >= 100_000, (
                            f"enrich.py slices resume_text at {upper.value}, "
                            f"must be >= 100K (line {node.lineno})"
                        )


# ---------------------------------------------------------------------------
# 5. Docker sanitizer — must match src/sanitizer.py limits
# ---------------------------------------------------------------------------

class TestDockerSanitizerSync:
    def test_docker_sanitizer_max_text_matches(self):
        """Docker copy of sanitizer.py must have same MAX_TEXT_LENGTH."""
        from pathlib import Path
        import re
        docker_path = Path("docker/pdf-parser/sanitizer.py")
        if not docker_path.exists():
            pytest.skip("Docker sanitizer not present")
        content = docker_path.read_text()
        match = re.search(r"MAX_TEXT_LENGTH\s*=\s*(\d+)", content)
        assert match, "MAX_TEXT_LENGTH not found in docker sanitizer"
        docker_limit = int(match.group(1))
        from src.sanitizer import MAX_TEXT_LENGTH
        assert docker_limit == MAX_TEXT_LENGTH, (
            f"Docker sanitizer MAX_TEXT_LENGTH={docker_limit} != "
            f"src/sanitizer.py MAX_TEXT_LENGTH={MAX_TEXT_LENGTH}"
        )


# ---------------------------------------------------------------------------
# 6. Global scan — no file slices resume text below 100K
# ---------------------------------------------------------------------------

class TestNoHiddenTruncation:
    """AST-scan all agent files to catch any resume_text[:N] with N < 100K.

    This prevents future regressions where someone adds a new truncation
    point without updating the limit.
    """

    AGENT_FILES = [
        "src/agents/runner.py",
        "src/agents/resume_to_md.py",
        "src/agents/enrich.py",
        "src/agents/screen.py",
        "src/agents/eval_agent.py",
        "src/agents/evaluate.py",
    ]

    def test_no_sub_100k_text_slices(self):
        """No agent file should slice resume/text variables below 100K."""
        import ast
        from pathlib import Path

        violations = []
        for filepath in self.AGENT_FILES:
            path = Path(filepath)
            if not path.exists():
                continue
            source = path.read_text()
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Subscript):
                    continue
                if not isinstance(node.slice, ast.Slice):
                    continue
                upper = node.slice.upper
                if not isinstance(upper, ast.Constant):
                    continue
                if not isinstance(upper.value, int):
                    continue
                # Only flag limits in the 1K-99K range that likely apply to resume text
                # (small limits like [:100] are for error messages, [:500] for excerpts)
                if 5_000 <= upper.value < 100_000:
                    # Check if the sliced variable name suggests resume/text content
                    if isinstance(node.value, ast.Name):
                        name = node.value.id.lower()
                        if any(kw in name for kw in ("resume", "text", "cleaned", "content")):
                            violations.append(
                                f"{filepath}:{node.lineno} — "
                                f"{node.value.id}[:{upper.value}]"
                            )
        assert not violations, (
            "Found resume text truncation below 100K:\n" +
            "\n".join(f"  {v}" for v in violations)
        )


# ---------------------------------------------------------------------------
# 7. Sanitizer constant sync — MAX_TEXT_LENGTH referenced consistently
# ---------------------------------------------------------------------------

class TestSanitizerConstants:
    def test_max_text_length_type(self):
        from src.sanitizer import MAX_TEXT_LENGTH
        assert isinstance(MAX_TEXT_LENGTH, int)
        assert MAX_TEXT_LENGTH > 0

    def test_max_line_length_reasonable(self):
        from src.sanitizer import MAX_LINE_LENGTH
        assert MAX_LINE_LENGTH >= 2000, "MAX_LINE_LENGTH too small"

    def test_long_lines_preserved_up_to_limit(self):
        """A single 2000-char line should not be truncated."""
        from src.sanitizer import sanitize_text, MAX_LINE_LENGTH
        long_line = "x" * MAX_LINE_LENGTH
        result = sanitize_text(long_line, source="test")
        assert len(result) == MAX_LINE_LENGTH
