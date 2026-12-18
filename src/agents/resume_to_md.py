"""Convert raw resume text to clean Markdown format."""

import logging
import subprocess
import json

logger = logging.getLogger(__name__)

CONVERT_PROMPT = """Convert this raw resume text into clean, well-structured Markdown.

Rules:
- Use ## for main sections (Education, Experience, Skills, Projects, etc.)
- Use ### for job titles / school names
- Use bullet points for responsibilities and achievements
- Bold company names, school names, and job titles
- Keep dates aligned (use em dash between start-end)
- Preserve all content, don't summarize or remove anything
- Clean up OCR artifacts, fix obvious formatting issues
- Don't add any content that isn't in the original

Resume text:
{resume_text}

Return ONLY the Markdown, no explanation or code blocks."""


def resume_text_to_markdown(resume_text: str, timeout: int = 60, candidate_id: str = "") -> str:
    """Convert raw resume text to Markdown using Claude."""
    if not resume_text.strip():
        return ""

    prompt = CONVERT_PROMPT.format(resume_text=resume_text[:100000])

    try:
        from src.llm import call as llm_call
        md = llm_call(prompt, step="md_conversion", candidate_id=candidate_id).strip()
    except Exception as e:
        logger.error("MD conversion failed: %s", e)
        return ""  # return empty so caller knows it failed

    # Remove wrapping code blocks if Claude added them
    if md.startswith("```markdown"):
        md = md[len("```markdown"):].strip()
    if md.startswith("```md"):
        md = md[len("```md"):].strip()
    if md.startswith("```"):
        md = md[3:].strip()
    if md.endswith("```"):
        md = md[:-3].strip()

    # Validate output is actually Markdown (need at least 2 of: headers, bold, bullets)
    import re
    has_header = bool(re.search(r'^#{1,3} ', md, re.MULTILINE))
    has_bold = "**" in md
    has_bullet = bool(re.search(r'^\s*[-*] \S', md, re.MULTILINE))
    if sum([has_header, has_bold, has_bullet]) < 2:
        logger.warning("MD conversion produced non-Markdown output, not saved")
        return ""

    return md
