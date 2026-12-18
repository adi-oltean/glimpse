"""Use documents constructed in memory so no applicant files are needed."""

from docx import Document
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from src.agents.resume_parser import extract_resume_text


def test_extract_txt(tmp_path):
    path = tmp_path / "sample.txt"
    path.write_text("Example profile\nSkills: Python, Go")
    assert "Python" in extract_resume_text(path)


def test_unsupported_format(tmp_path):
    assert extract_resume_text(tmp_path / "sample.xyz") == ""


def test_nonexistent_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        extract_resume_text(tmp_path / "missing.pdf")


def test_extract_docx(tmp_path):
    path = tmp_path / "sample.docx"
    doc = Document()
    doc.add_paragraph("Generated example")
    doc.save(path)
    assert "Generated example" in extract_resume_text(path)


def test_extract_pdf(tmp_path):
    path = tmp_path / "sample.pdf"
    writer = PdfWriter()
    page = writer.add_blank_page(300, 300)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 10 200 Td (Example text) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    writer.write(path)
    assert "Example text" in extract_resume_text(path)
