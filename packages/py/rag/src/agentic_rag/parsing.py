"""Turn uploaded files into text.

File type is decided from the *content* (magic bytes and structure), never
from the client supplied filename or Content-Type alone: an attacker controls
both. Anything that is not one of the supported kinds is rejected.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass, field
from typing import Literal

from bs4 import BeautifulSoup
from docx import Document as DocxDocument
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from agentic_core.errors import UnprocessableError, UnsupportedMediaTypeError
from agentic_core.text import strip_invisible

DocumentKind = Literal["pdf", "docx", "markdown", "html", "text"]

CONTENT_TYPES: dict[DocumentKind, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "markdown": "text/markdown",
    "html": "text/html",
    "text": "text/plain",
}
_TEXT_EXTENSIONS: dict[str, DocumentKind] = {
    "md": "markdown",
    "markdown": "markdown",
    "html": "html",
    "htm": "html",
    "txt": "text",
}
_MAX_PDF_PAGES = 2000
_MAX_DOCX_UNCOMPRESSED = 200 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    kind: DocumentKind
    text: str
    title: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)


def detect_kind(filename: str, data: bytes) -> DocumentKind:
    """Identify the document type from its bytes. Raises for unsupported content."""
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = set(archive.namelist())
                total = sum(info.file_size for info in archive.infolist())
        except zipfile.BadZipFile as exc:
            raise UnsupportedMediaTypeError("the file is not a valid DOCX document") from exc
        if "word/document.xml" not in names:
            raise UnsupportedMediaTypeError("only DOCX office documents are supported")
        if total > _MAX_DOCX_UNCOMPRESSED:
            raise UnprocessableError("the document is too large when decompressed")
        return "docx"
    if extension not in _TEXT_EXTENSIONS:
        raise UnsupportedMediaTypeError(
            "unsupported file type; upload PDF, DOCX, Markdown, HTML or plain text"
        )
    if b"\x00" in data:
        raise UnsupportedMediaTypeError("the file looks binary, not text")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UnsupportedMediaTypeError("text files must be UTF-8 encoded") from exc
    return _TEXT_EXTENSIONS[extension]


def parse_document(kind: DocumentKind, data: bytes) -> ParsedDocument:
    parsers = {
        "pdf": _parse_pdf,
        "docx": _parse_docx,
        "html": _parse_html,
        "markdown": _parse_text,
        "text": _parse_text,
    }
    parsed = parsers[kind](data)
    # Normalise before chunking and embedding: invisible characters can hide
    # instructions from a reviewer while still reaching the model (LLM09:2026).
    visible = strip_invisible(parsed.text.replace("\x00", ""))[0]
    text = "\n".join(line.rstrip() for line in visible.splitlines()).strip()
    if not text:
        raise UnprocessableError("no text could be extracted from the document")
    return ParsedDocument(kind=kind, text=text, title=parsed.title, metadata=parsed.metadata)


def _parse_pdf(data: bytes) -> ParsedDocument:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise UnprocessableError("encrypted PDF files are not supported")
        if len(reader.pages) > _MAX_PDF_PAGES:
            raise UnprocessableError(f"PDF files are limited to {_MAX_PDF_PAGES} pages")
        pages = [page.extract_text() or "" for page in reader.pages]
        title = reader.metadata.title if reader.metadata else None
    except PyPdfError as exc:
        raise UnprocessableError("the PDF could not be read") from exc
    return ParsedDocument(
        kind="pdf",
        text="\n\n".join(pages),
        title=str(title) if title else None,
        metadata={"pages": len(pages)},
    )


def _parse_docx(data: bytes) -> ParsedDocument:
    try:
        document = DocxDocument(io.BytesIO(data))
    except Exception as exc:  # python-docx raises several unrelated error types
        raise UnprocessableError("the DOCX file could not be read") from exc
    parts = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    title = document.core_properties.title or None
    return ParsedDocument(kind="docx", text="\n\n".join(parts), title=title)


def _parse_html(data: bytes) -> ParsedDocument:
    soup = BeautifulSoup(data.decode("utf-8"), "html.parser")
    for element in soup(["script", "style", "noscript", "template", "iframe"]):
        element.decompose()
    title = soup.title.get_text(strip=True) if soup.title else None
    return ParsedDocument(kind="html", text=soup.get_text("\n", strip=True), title=title or None)


def _parse_text(data: bytes) -> ParsedDocument:
    text = data.decode("utf-8")
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    title = first.lstrip("# ").strip() if first.startswith("#") else None
    return ParsedDocument(kind="text", text=text, title=title or None)
