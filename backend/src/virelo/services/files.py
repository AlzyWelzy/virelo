# SPDX-License-Identifier: AGPL-3.0-or-later
"""File type detection and safe serving rules for user-supplied files.

The declared Content-Type of an upload is not trusted: the type is sniffed from the first bytes. Anything
that a browser could execute (HTML, SVG, XML, JavaScript) is only ever served as an attachment.
"""

from __future__ import annotations

import re
import unicodedata

_MAGIC: list[tuple[bytes, int, str]] = [
    (b"\x89PNG\r\n\x1a\n", 0, "image/png"),
    (b"\xff\xd8\xff", 0, "image/jpeg"),
    (b"GIF87a", 0, "image/gif"),
    (b"GIF89a", 0, "image/gif"),
    (b"%PDF-", 0, "application/pdf"),
    (b"fLaC", 0, "audio/flac"),
    (b"OggS", 0, "audio/ogg"),
    (b"ID3", 0, "audio/mpeg"),
    (b"\x1aE\xdf\xa3", 0, "video/webm"),
    (b"PK\x03\x04", 0, "application/zip"),
]

INLINE_SAFE = {
    "image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf",
    "audio/wav", "audio/mpeg", "audio/ogg", "audio/flac", "audio/mp4",
    "video/mp4", "video/webm", "text/plain",
}  # fmt: skip

_OFFICE = {
    "word/": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "ppt/": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xl/": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

_TEXT_EXT = {
    ".txt": "text/plain", ".md": "text/markdown", ".csv": "text/csv", ".json": "application/json",
    ".html": "text/html", ".htm": "text/html", ".xml": "application/xml", ".svg": "image/svg+xml",
    ".py": "text/x-python", ".ts": "text/plain", ".js": "text/javascript", ".yaml": "text/yaml",
    ".yml": "text/yaml", ".rst": "text/plain", ".srt": "text/plain", ".vtt": "text/vtt",
}  # fmt: skip


def sniff(head: bytes, name: str) -> str:
    """Best-effort MIME type from content (and, for text, the extension)."""
    for magic, offset, mime in _MAGIC:
        if head[offset : offset + len(magic)] == magic:
            if mime == "application/zip":
                for prefix, office in _OFFICE.items():
                    if prefix.encode() in head[:4096]:
                        return office
            return mime
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        return "audio/mp4" if brand in (b"M4A ", b"M4B ") else "video/mp4"
    if head[:2] == b"\xff\xfb" or head[:2] == b"\xff\xf3":
        return "audio/mpeg"
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    try:
        head[:2048].decode("utf-8")
        is_text = b"\x00" not in head[:2048]
    except UnicodeDecodeError:
        is_text = False
    if is_text:
        if head.lstrip()[:5].lower() in (b"<!doc", b"<html") or head.lstrip()[:4] == b"<svg":
            return "text/html" if b"<svg" not in head[:200] else "image/svg+xml"
        return _TEXT_EXT.get(ext, "text/plain")
    return "application/octet-stream"


def kind_of(mime: str) -> str:
    if mime.startswith("image/") and mime != "image/svg+xml":
        return "image"
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("audio/"):
        return "audio"
    if (
        mime in ("application/pdf", "application/json")
        or mime.startswith("text/")
        or "officedocument" in mime
    ):
        return "document"
    return "file"


def safe_name(name: str) -> str:
    name = unicodedata.normalize("NFKC", name).replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f\"<>|:*?]", "_", name).strip(" .") or "file"
    return name[:200]


def content_disposition(name: str, mime: str, download: bool) -> str:
    inline = mime in INLINE_SAFE and not download
    ascii_name = safe_name(name).encode("ascii", "replace").decode().replace("?", "_")
    from urllib.parse import quote

    return f"{'inline' if inline else 'attachment'}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(safe_name(name))}"


def serve_type(mime: str) -> str:
    """Never let the browser interpret stored content as an active document."""
    return mime if mime in INLINE_SAFE else "application/octet-stream"
