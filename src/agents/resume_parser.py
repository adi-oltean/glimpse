"""Extract text from PDF and DOCX resume files."""

import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)


def extract_text_from_pdf(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(path)
    return "\n".join(page.extract_text() or "" for page in reader.pages).strip()


def extract_text_from_docx(path: Path) -> str:
    """Extract text from DOCX using multiple methods for robustness."""
    # Method 1: mammoth (handles complex formatting well)
    try:
        import mammoth

        with open(path, "rb") as f:
            result = mammoth.extract_raw_text(f)
        text = result.value.strip()
        if text:
            return text
    except Exception as e:
        logger.debug("mammoth failed on %s: %s", path, e)

    # Method 2: python-docx (paragraphs + tables)
    try:
        from docx import Document

        doc = Document(str(path))
        parts = []
        for p in doc.paragraphs:
            if p.text.strip():
                parts.append(p.text)
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        text = "\n".join(parts).strip()
        if text:
            return text
    except Exception as e:
        logger.debug("python-docx failed on %s: %s", path, e)

    return ""


def extract_resume_text(path: Path) -> str:
    """Extract text from a resume file (PDF or DOCX)."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return extract_text_from_pdf(path)
    elif suffix in (".docx", ".doc"):
        return extract_text_from_docx(path)
    elif suffix == ".txt":
        return path.read_text(errors="replace").strip()
    else:
        logger.warning("Unsupported file type: %s", suffix)
        return ""
