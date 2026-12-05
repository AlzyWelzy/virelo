# SPDX-License-Identifier: AGPL-3.0-or-later
"""Turn files into text sections with locations (page, slide, sheet, heading) for citations.

Parsing runs on untrusted files, so every parser is bounded: page/size limits, and no macros or external
resources are ever evaluated (python-docx/pptx/openpyxl read XML only; pypdf does not run JavaScript).
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from typing import Any

MAX_PAGES = 2000
MAX_CHARS = 20_000_000
# Office files are zip archives: refuse ones that unpack to more than this (a "zip bomb" would exhaust memory).
MAX_UNPACKED_BYTES = 300 * 1024**2
MAX_XLSX_COLUMNS = 500


@dataclass
class Section:
    text: str
    meta: dict[str, Any] = field(default_factory=dict)


class UnsupportedDocument(Exception):
    pass


def parse(data: bytes, mime: str, name: str) -> list[Section]:
    """Sections of text. Raises UnsupportedDocument with a reason a person can act on for any file that cannot
    be read (an unsupported type, a damaged or password-protected file, a zip bomb)."""
    try:
        sections = _parse(data, mime, name)
    except UnsupportedDocument:
        raise
    except Exception as e:
        raise UnsupportedDocument(
            f"Could not read this file ({type(e).__name__}); it may be damaged or password-protected."
        ) from e
    return [Section(clean_text(sec.text), _clean_meta(sec.meta)) for sec in sections]


def clean_text(text: str) -> str:
    """Text the database can store: no NUL characters and no lone surrogates (PDFs can contain both)."""
    text = text.replace("\x00", "")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        text = text.encode("utf-8", "replace").decode("utf-8")
    return text


def _clean_meta(meta: dict[str, Any]) -> dict[str, Any]:
    return {k: clean_text(v) if isinstance(v, str) else v for k, v in meta.items()}


def _check_zip(data: bytes) -> None:
    import zipfile

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED_BYTES:
            raise UnsupportedDocument(
                f"This file unpacks to more than {MAX_UNPACKED_BYTES // 1024**2} MB, which is not supported."
            )


def _parse(data: bytes, mime: str, name: str) -> list[Section]:
    if mime == "application/pdf":
        return _pdf(data)
    if mime.endswith("wordprocessingml.document"):
        return _docx(data)
    if mime.endswith("presentationml.presentation"):
        return _pptx(data)
    if mime.endswith("spreadsheetml.sheet"):
        return _xlsx(data)
    if mime == "text/html":
        from virelo.agents.tools import _TextExtractor

        ex = _TextExtractor()
        ex.feed(data.decode("utf-8", "replace")[:MAX_CHARS])
        return [Section(ex.text(), {"title": ex.title.strip()})]
    if mime == "text/csv":
        rows = list(csv.reader(io.StringIO(data.decode("utf-8", "replace")[:MAX_CHARS])))
        return [Section("\n".join(" | ".join(r) for r in rows))]
    if mime == "application/json":
        try:
            return [Section(json.dumps(json.loads(data), indent=1, ensure_ascii=False)[:MAX_CHARS])]
        except ValueError:
            pass
    if mime.startswith("text/") or mime in ("application/json", "application/xml"):
        text = data.decode("utf-8", "replace")[:MAX_CHARS]
        if name.lower().endswith((".md", ".markdown", ".rst")) or mime == "text/markdown":
            return _markdown(text)
        return [Section(text)]
    raise UnsupportedDocument(f"Cannot extract text from {mime}")


def _pdf(data: bytes) -> list[Section]:
    from pypdf import PdfReader

    r = PdfReader(io.BytesIO(data))
    out = []
    for i, page in enumerate(r.pages[:MAX_PAGES]):
        t = (page.extract_text() or "").strip()
        if t:
            out.append(Section(t, {"page": i + 1}))
    if not out:
        raise UnsupportedDocument("This PDF has no extractable text (it may be scanned images).")
    return out


def _docx(data: bytes) -> list[Section]:
    import docx

    _check_zip(data)
    d = docx.Document(io.BytesIO(data))
    out: list[Section] = []
    heading = ""
    buf: list[str] = []

    def flush() -> None:
        if buf:
            out.append(Section("\n".join(buf), {"heading": heading} if heading else {}))
            buf.clear()

    for p in d.paragraphs:
        if p.style is not None and p.style.name.lower().startswith("heading") and p.text.strip():
            flush()
            heading = p.text.strip()
        if p.text.strip():
            buf.append(p.text)
    for t in d.tables:
        for row in t.rows:
            buf.append(" | ".join(c.text.strip() for c in row.cells))
    flush()
    return out


def _pptx(data: bytes) -> list[Section]:
    from pptx import Presentation

    _check_zip(data)
    prs = Presentation(io.BytesIO(data))
    out = []
    for i, slide in enumerate(prs.slides):
        texts = [
            sh.text_frame.text
            for sh in slide.shapes
            if getattr(sh, "has_text_frame", False) and sh.text_frame.text.strip()
        ]
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                texts.append(f"Notes: {notes}")
        if texts:
            out.append(Section("\n".join(texts), {"slide": i + 1}))
    return out


def _xlsx(data: bytes) -> list[Section]:
    from openpyxl import load_workbook

    _check_zip(data)
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        lines = []
        for row in ws.iter_rows(values_only=True, max_row=20000, max_col=MAX_XLSX_COLUMNS):
            if any(v is not None for v in row):
                lines.append(" | ".join("" if v is None else str(v) for v in row))
        if lines:
            out.append(Section("\n".join(lines), {"sheet": ws.title}))
    return out


def _markdown(text: str) -> list[Section]:
    out: list[Section] = []
    heading, buf = "", []
    for line in text.splitlines():
        if line.startswith("#"):
            if buf:
                out.append(Section("\n".join(buf), {"heading": heading} if heading else {}))
                buf = []
            heading = line.lstrip("#").strip()
        buf.append(line)
    if buf:
        out.append(Section("\n".join(buf), {"heading": heading} if heading else {}))
    return out


def chunk(sections: list[Section], size: int = 2400, overlap: int = 300) -> list[Section]:
    """Split sections into ~600-token chunks on paragraph/sentence boundaries, keeping location metadata."""
    out: list[Section] = []
    for sec in sections:
        text = sec.text.strip()
        while text:
            if len(text) <= size:
                out.append(Section(text, dict(sec.meta)))
                break
            cut = text.rfind("\n\n", 0, size)
            if cut < size // 2:
                cut = text.rfind(". ", 0, size)
            if cut < size // 2:
                cut = text.rfind(" ", 0, size)
            if cut < size // 2:
                cut = size
            out.append(Section(text[: cut + 1].strip(), dict(sec.meta)))
            text = text[max(cut + 1 - overlap, 1) :].lstrip()
    return [c for c in out if len(c.text) >= 20 or len(out) == 1]
