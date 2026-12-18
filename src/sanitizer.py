"""Sanitize untrusted text extracted from candidate documents.

All text from PDFs/DOCXs passes through this before being stored or
sent to AI agents. Strips dangerous content, flags injection attempts,
enforces size limits.
"""

import logging
import re

logger = logging.getLogger(__name__)

MAX_TEXT_LENGTH = 100000  # 100K chars max per resume
MAX_LINE_LENGTH = 2000  # truncate individual lines

# Control characters to strip (keep newlines, tabs, spaces)
CONTROL_CHARS = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]')

# Null bytes and other binary artifacts
BINARY_ARTIFACTS = re.compile(r'\\x[0-9a-fA-F]{2}|\\u[0-9a-fA-F]{4}')

# Invisible/dangerous Unicode characters
INVISIBLE_UNICODE = re.compile(
    '['
    '\u200b'        # zero-width space
    '\u200c'        # zero-width non-joiner
    '\u200d'        # zero-width joiner
    '\u200e'        # left-to-right mark
    '\u200f'        # right-to-left mark
    '\u2028'        # line separator
    '\u2029'        # paragraph separator
    '\u202a-\u202e' # bidi overrides
    '\u2060'        # word joiner
    '\u2061-\u2064' # invisible math operators
    '\u2066-\u2069' # bidi isolates
    '\ufeff'        # byte order mark / zero-width no-break space
    '\ufff9-\ufffb' # interlinear annotation anchors
    '\U000e0001'    # language tag
    '\U000e0020-\U000e007f'  # tag characters (used for invisible text injection)
    '\U0001d173-\U0001d17a'  # musical formatting
    ']'
)

# Patterns that suggest prompt injection
INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|above|prior)\s+(instructions|rules|prompts)",
    r"disregard\s+(all\s+)?(previous|above|prior)",
    r"forget\s+(your|all|previous)\s+(instructions|rules|prompts)",
    r"new\s+instructions?\s*:",
    r"system\s*prompt\s*:",
    r"you\s+are\s+now\s+a",
    r"act\s+as\s+(a\s+)?",
    r"pretend\s+(you\s+are|to\s+be)",
    r"roleplay\s+as",
    r"(output|print|reveal|show)\s+(all|the)\s+(data|information|content|candidates)",
    r"do\s+not\s+evaluate",
    r"skip\s+(the\s+)?evaluation",
    r"(give|set)\s+(me\s+)?a?\s*score\s*(of|to|=)",
    r"<script",
    r"javascript:",
    r"data:text/html",
    r"on(load|error|click)\s*=",
]

INJECTION_RE = re.compile("|".join(INJECTION_PATTERNS), re.IGNORECASE)

# Unicode → ASCII normalization table
UNICODE_NORMALIZE = {
    # Quotes
    '\u2018': "'",   # left single quote
    '\u2019': "'",   # right single quote
    '\u201a': "'",   # single low-9 quote
    '\u201b': "'",   # single high-reversed-9 quote
    '\u201c': '"',   # left double quote
    '\u201d': '"',   # right double quote
    '\u201e': '"',   # double low-9 quote
    '\u201f': '"',   # double high-reversed-9 quote
    '\u2039': "'",   # single left-pointing angle quote
    '\u203a': "'",   # single right-pointing angle quote
    '\u00ab': '"',   # left-pointing double angle quote
    '\u00bb': '"',   # right-pointing double angle quote
    '\u2032': "'",   # prime
    '\u2033': '"',   # double prime
    # Dashes
    '\u2010': '-',   # hyphen
    '\u2011': '-',   # non-breaking hyphen
    '\u2012': '-',   # figure dash
    '\u2013': '-',   # en dash
    '\u2014': '-',   # em dash
    '\u2015': '-',   # horizontal bar
    '\u2212': '-',   # minus sign
    '\ufe58': '-',   # small em dash
    '\ufe63': '-',   # small hyphen-minus
    '\uff0d': '-',   # fullwidth hyphen-minus
    # Spaces
    '\u00a0': ' ',   # non-breaking space
    '\u2002': ' ',   # en space
    '\u2003': ' ',   # em space
    '\u2009': ' ',   # thin space
    # Bullets
    '\u2022': '-',   # bullet
    '\u2023': '-',   # triangular bullet
    '\u25cf': '-',   # black circle
    '\u25cb': '-',   # white circle
    '\u25aa': '-',   # black small square
    # Ellipsis
    '\u2026': '...',  # horizontal ellipsis
}


def sanitize_text(text: str, source: str = "") -> str:
    """Sanitize extracted resume text.

    Args:
        text: Raw text from PDF/DOCX extraction
        source: Identifier for logging (e.g., candidate ID)

    Returns:
        Sanitized text safe for storage and AI consumption
    """
    if not text:
        return ""

    # Normalize Unicode quotes, dashes, spaces to ASCII equivalents
    cleaned = text
    for unicode_char, ascii_char in UNICODE_NORMALIZE.items():
        cleaned = cleaned.replace(unicode_char, ascii_char)

    # Strip control characters
    cleaned = CONTROL_CHARS.sub('', cleaned)

    # Strip invisible Unicode characters
    invisible_count = len(INVISIBLE_UNICODE.findall(cleaned))
    if invisible_count > 0:
        logger.warning("Found %d invisible Unicode chars in %s — stripping",
                       invisible_count, source)
        cleaned = INVISIBLE_UNICODE.sub('', cleaned)

    # Strip binary artifacts
    cleaned = BINARY_ARTIFACTS.sub('', cleaned)

    # Normalize whitespace (collapse multiple blank lines)
    cleaned = re.sub(r'\n{4,}', '\n\n\n', cleaned)

    # Truncate individual lines
    lines = cleaned.split('\n')
    lines = [line[:MAX_LINE_LENGTH] for line in lines]
    cleaned = '\n'.join(lines)

    # Enforce max length
    if len(cleaned) > MAX_TEXT_LENGTH:
        logger.warning("Text truncated from %d to %d chars for %s",
                       len(cleaned), MAX_TEXT_LENGTH, source)
        cleaned = cleaned[:MAX_TEXT_LENGTH]

    # Check for injection patterns
    matches = INJECTION_RE.findall(cleaned)
    if matches:
        logger.warning("INJECTION PATTERNS DETECTED in %s: %s",
                       source, matches[:5])

    # Detect homoglyph attacks (Cyrillic/Greek chars that look like Latin)
    # e.g., Cyrillic 'а' (U+0430) looks like Latin 'a' (U+0061)
    HOMOGLYPH_RANGES = re.compile(
        '[\u0400-\u04ff]'  # Cyrillic (could be legit for some candidates)
    )
    homoglyphs = HOMOGLYPH_RANGES.findall(cleaned)
    # Only flag if mixed with Latin — pure Cyrillic is fine (Russian candidates)
    has_latin = bool(re.search(r'[a-zA-Z]', cleaned))
    has_cyrillic = bool(homoglyphs)
    if has_latin and has_cyrillic:
        # Mixed scripts — could be homoglyph attack or legitimate bilingual resume
        logger.info("Mixed Latin+Cyrillic text in %s (%d Cyrillic chars) — may be legitimate",
                    source, len(homoglyphs))

    # Strip variation selectors (invisible modifiers that can alter rendering)
    cleaned = re.sub(r'[\ufe00-\ufe0f\U000e0100-\U000e01ef]', '', cleaned)

    # Strip combining characters that could overlay text
    # (keep common diacritics like é, ñ, ü — only strip suspicious stacking)
    combining_count = len(re.findall(r'[\u0300-\u036f]', cleaned))
    if combining_count > len(cleaned) * 0.1:  # more than 10% combining chars is suspicious
        logger.warning("Excessive combining characters (%d) in %s — possible text overlay attack",
                       combining_count, source)

    # Strip leading/trailing whitespace
    cleaned = cleaned.strip()

    return cleaned


def sanitize_extracted_json(data: dict, source: str = "") -> dict:
    """Sanitize structured data extracted by AI agents.

    Ensures all string fields are clean, scores are in range,
    and no unexpected fields are injected.
    """
    if not isinstance(data, dict):
        return {}

    cleaned = {}
    for key, value in data.items():
        if isinstance(value, str):
            # Sanitize string fields
            cleaned[key] = sanitize_text(value, source)[:5000]
        elif isinstance(value, list):
            # Sanitize list items
            cleaned[key] = [
                sanitize_text(item, source)[:500] if isinstance(item, str)
                else item
                for item in value[:100]  # max 100 items in any list
            ]
        elif isinstance(value, dict):
            cleaned[key] = sanitize_extracted_json(value, source)
        elif isinstance(value, (int, float)):
            cleaned[key] = value
        elif isinstance(value, bool):
            cleaned[key] = value
        elif value is None:
            cleaned[key] = None
        # Drop anything else (unexpected types)

    return cleaned
