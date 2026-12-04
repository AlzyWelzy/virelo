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


@dataclass
class Section:
    text: str
    meta: dict[str, Any] = field(default_factory=dict)


class UnsupportedDocument(Exception):
    pass


def parse(data: bytes, mime: str, name: str) -> list[Section]:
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

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        lines = []
        for row in ws.iter_rows(values_only=True, max_row=20000):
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
