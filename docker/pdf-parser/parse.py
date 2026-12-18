"""Isolated PDF/DOCX text extractor.

Runs inside a sandboxed Docker container with no network access.
Reads a single file from /input/, writes plain text to /output/.

Usage (from Docker):
  docker run --rm --network none \
    -v /path/to/file.pdf:/input/file.pdf:ro \
    -v /path/to/output:/output \
    pdf-parser file.pdf
"""

import sys
from pathlib import Path


def extract_pdf(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(path)
    return "\n".join(page.extract_text() or "" for page in reader.pages).strip()


def extract_docx(path: Path) -> str:
    # Try mammoth first (handles complex formatting)
    try:
        import mammoth
        with open(path, "rb") as f:
            result = mammoth.extract_raw_text(f)
        if result.value.strip():
            return result.value.strip()
    except Exception:
        pass

    # Fallback: python-docx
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
        if parts:
            return "\n".join(parts).strip()
    except Exception:
        pass

    return ""


def extract_txt(path: Path) -> str:
    return path.read_text(errors="replace").strip()


def main():
    if len(sys.argv) < 2:
        print("Usage: parse.py <filename>", file=sys.stderr)
        sys.exit(1)

    filename = sys.argv[1]
    input_path = Path("/input") / filename

    if not input_path.exists():
        print(f"File not found: {input_path}", file=sys.stderr)
        sys.exit(1)

    suffix = input_path.suffix.lower()
    if suffix == ".pdf":
        text = extract_pdf(input_path)
    elif suffix in (".docx", ".doc"):
        text = extract_docx(input_path)
    elif suffix == ".txt":
        text = extract_txt(input_path)
    else:
        print(f"Unsupported format: {suffix}", file=sys.stderr)
        sys.exit(1)

    # Sanitize before writing
    from sanitizer import sanitize_text
    clean = sanitize_text(text, source=filename)

    # Write to output
    output_path = Path("/output") / (input_path.stem + ".txt")
    output_path.write_text(clean)

    print(f"Extracted {len(text)} chars, sanitized to {len(clean)} chars from {filename}", file=sys.stderr)


if __name__ == "__main__":
    main()
