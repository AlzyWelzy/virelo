# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import io

import pytest
from docx import Document
from openpyxl import Workbook
from pptx import Presentation

from virelo.knowledge.parse import UnsupportedDocument, chunk, parse
from virelo.services.files import kind_of, safe_name, serve_type, sniff


def test_markdown_sections_keep_headings():
    secs = parse(b"# A\n\nalpha text\n\n## B\n\nbeta text\n", "text/markdown", "x.md")
    joined = " ".join(s.text for s in secs)
    assert "alpha" in joined and "beta" in joined
    assert any(s.meta.get("heading") == "B" for s in secs)


def test_docx_xlsx_pptx():
    d = Document()
    d.add_heading("Title", 1)
    d.add_paragraph("hello docx")
    b = io.BytesIO()
    d.save(b)
    data = b.getvalue()
    mime = sniff(data[:8192], "a.docx")
    assert mime.endswith("wordprocessingml.document")
    assert "hello docx" in " ".join(s.text for s in parse(data, mime, "a.docx"))

    wb = Workbook()
    wb.active.append(["name", "qty"])
    wb.active.append(["apples", 3])
    b = io.BytesIO()
    wb.save(b)
    data = b.getvalue()
    mime = sniff(data[:8192], "a.xlsx")
    assert mime.endswith("spreadsheetml.sheet")
    assert "apples" in " ".join(s.text for s in parse(data, mime, "a.xlsx"))

    pr = Presentation()
    sl = pr.slides.add_slide(pr.slide_layouts[1])
    sl.shapes.title.text = "Slide heading"
    b = io.BytesIO()
    pr.save(b)
    data = b.getvalue()
    mime = sniff(data[:8192], "a.pptx")
    assert mime.endswith("presentationml.presentation")
    secs = parse(data, mime, "a.pptx")
    assert secs[0].meta.get("slide") == 1 and "Slide heading" in secs[0].text


def test_html_strips_scripts():
    secs = parse(
        b"<html><script>evil()</script><body><h1>T</h1><p>visible</p></body></html>", "text/html", ""
    )
    text = " ".join(s.text for s in secs)
    assert "visible" in text and "evil" not in text


def test_unsupported():
    with pytest.raises(UnsupportedDocument):
        parse(b"\x00\x01\x02", "application/octet-stream", "x.bin")


def test_chunk_sizes_and_overlap():
    secs = parse(("word " * 3000).encode(), "text/plain", "x.txt")
    chunks = chunk(secs, size=1000, overlap=100)
    assert len(chunks) > 10
    assert all(len(c.text) <= 1100 for c in chunks)


def test_sniff_and_serving():
    assert sniff(b"\x89PNG\r\n\x1a\n" + b"0" * 20, "x.bin") == "image/png"
    assert sniff(b"%PDF-1.7", "x") == "application/pdf"
    assert sniff(b"<!doctype html><html>", "x.txt") == "text/html"
    assert kind_of("image/png") == "image" and kind_of("image/svg+xml") == "file"
    # Active content is never served inline.
    assert serve_type("text/html") == "application/octet-stream"
    assert serve_type("image/svg+xml") == "application/octet-stream"
    assert serve_type("image/png") == "image/png"
    assert safe_name("../../etc/passwd") == "passwd"
    assert safe_name('a"b<c>.txt') == "a_b_c_.txt"
