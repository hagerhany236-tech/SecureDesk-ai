import io
import os

from docx import Document as DocxDocument
from pypdf import PdfReader

SUPPORTED = {".pdf": "pdf", ".docx": "docx", ".txt": "txt"}


class UnsupportedFileType(ValueError):
    pass


class EmptyDocument(ValueError):
    pass


def file_type_for(filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    if ext not in SUPPORTED:
        raise UnsupportedFileType(f"Unsupported file type '{ext}'. Allowed: PDF, DOCX, TXT")
    return SUPPORTED[ext]


def extract_text(file_type: str, data: bytes) -> str:
    if file_type == "pdf":
        reader = PdfReader(io.BytesIO(data))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    elif file_type == "docx":
        doc = DocxDocument(io.BytesIO(data))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        text = "\n".join(parts)
    else:
        text = data.decode("utf-8", errors="replace")

    text = text.replace("\x00", "").strip()
    if not text:
        raise EmptyDocument("No extractable text found (scanned PDFs are not supported in the MVP)")
    return text
