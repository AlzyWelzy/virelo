# SPDX-License-Identifier: AGPL-3.0-or-later
"""Export archives (personal and workspace) and workspace import.

Archives are ZIP files streamed straight into object storage as an S3 multipart upload, so an export
never needs local disk or memory proportional to its size. Workspace archives are portable between Virelo
installations: `workspace.import` reads one back into any workspace, re-creating conversations (with their
history usable by the assistant), files with their provenance and lineage, and knowledge collections,
whose documents are then re-indexed.

Archive layout (workspace export, format `virelo-workspace-export`, version 1):

    manifest.json                    format, version, counts, workspace name
    README.txt
    conversations/<id>.json          title, times, messages (role, content, display parts, time)
    conversations/<id>.md            the same conversation as readable Markdown
    assets/index.json                metadata of every file: name, type, sha256, provenance, parent
    assets/files/<id>/<name>         the original bytes
    knowledge/collections.json       collections and their documents (title, source URL, asset id)

Archives being imported are untrusted input: entry names are only looked up, never extracted to disk;
sizes, counts and compression ratios are bounded; every JSON document is validated; file types are sniffed
again from the content instead of trusting the archive.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import time
import uuid
import zipfile
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from virelo import __version__

WORKSPACE_FORMAT = "virelo-workspace-export"
PERSONAL_FORMAT = "virelo-personal-export"
VERSION = 1
PART_SIZE = 16 * 1024**2  # S3 multipart parts (minimum 5 MB except the last)
READ_CHUNK = 1024**2

# Import limits (untrusted archives). Entry names are never used as file-system paths (nothing is
# extracted to disk), and every entry's declared size bounds what is decompressed from it: Python's zipfile
# stops at the size in the central directory and checks the CRC.
MAX_ENTRIES = 200_000
MAX_TOTAL_BYTES = 200 * 1024**3
MAX_JSON_BYTES = 256 * 1024**2  # one JSON document
MAX_TOTAL_JSON_BYTES = 1024**3  # all JSON documents together (they are parsed in memory)
MAX_CONVERSATIONS = 50_000
MAX_RATIO = 200  # uncompressed / compressed, per entry over 1 MB and for the whole archive
RATIO_SLACK = 64 * 1024**2  # small archives may compress better than MAX_RATIO as a whole
ALLOWED_COMPRESSION = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
INLINE_LIMIT = 64 * 1024**2  # files up to this size are uploaded in one request


class ArchiveError(Exception):
    """The archive is not a usable Virelo export. The message is shown to the user."""


# ---------------------------------------------------------------------------- streaming ZIP into S3


class S3PartWriter:
    """A write-only, non-seekable file object that uploads what is written as S3 multipart parts.

    `zipfile` supports unseekable outputs (it writes data descriptors), so a whole archive streams through
    a buffer of one part. Uses the synchronous boto3 client; run it in a thread.
    """

    def __init__(self, client: Any, bucket: str, key: str, part_size: int = PART_SIZE) -> None:
        self.client, self.bucket, self.key, self.part_size = client, bucket, key, part_size
        self.upload_id = client.create_multipart_upload(
            Bucket=bucket, Key=key, ContentType="application/zip"
        )["UploadId"]
        self.buf = bytearray()
        self.parts: list[dict[str, Any]] = []
        self.size = 0
        self._sha = hashlib.sha256()
        self.done = False

    def write(self, b: bytes | bytearray | memoryview) -> int:
        data = bytes(b)
        self.buf += data
        self.size += len(data)
        self._sha.update(data)
        while len(self.buf) >= self.part_size:
            self._put(bytes(self.buf[: self.part_size]))
            del self.buf[: self.part_size]
        return len(data)

    def flush(self) -> None:
        pass

    def _put(self, data: bytes) -> None:
        n = len(self.parts) + 1
        r = self.client.upload_part(
            Bucket=self.bucket, Key=self.key, UploadId=self.upload_id, PartNumber=n, Body=data
        )
        self.parts.append({"PartNumber": n, "ETag": r["ETag"]})

    def finish(self) -> tuple[str, int]:
        if self.buf or not self.parts:
            self._put(bytes(self.buf))
            self.buf.clear()
        self.client.complete_multipart_upload(
            Bucket=self.bucket, Key=self.key, UploadId=self.upload_id, MultipartUpload={"Parts": self.parts}
        )
        self.done = True
        return self._sha.hexdigest(), self.size

    def abort(self) -> None:
        if self.done:
            return
        # Best effort; an abandoned multipart upload only costs storage until it is cleaned up.
        with contextlib.suppress(Exception):
            self.client.abort_multipart_upload(Bucket=self.bucket, Key=self.key, UploadId=self.upload_id)


@dataclass
class Entry:
    """One archive member: inline bytes, or an object in storage streamed in when the archive is written."""

    name: str
    data: bytes | None = None
    storage_key: str | None = None
    size: int = 0
    compress: bool = True
    # Built when written, from the names of entries whose objects were missing (keeps indexes consistent).
    build: Callable[[list[str]], bytes] | None = None


@dataclass
class Progress:
    done: int = 0
    total: int = 0
    missing: list[str] = field(default_factory=list)

    @property
    def fraction(self) -> float:
        return min(1.0, self.done / self.total) if self.total else 0.0


_COMPRESSED_KINDS = ("image/", "video/", "audio/")
_COMPRESSED_MIMES = {"application/zip", "application/pdf", "application/gzip"}


def should_compress(mime: str) -> bool:
    return not (mime.startswith(_COMPRESSED_KINDS) or mime in _COMPRESSED_MIMES or "openxmlformats" in mime)


def write_zip(client: Any, bucket: str, entries: list[Entry], out: Any, progress: Progress) -> None:
    """Write `entries` as a ZIP to `out` (synchronous; run in a thread)."""
    from botocore.exceptions import ClientError

    progress.total = sum(e.size if e.data is None else len(e.data) for e in entries) or 1
    stamp = datetime.now(UTC).timetuple()[:6]
    with zipfile.ZipFile(out, "w", allowZip64=True) as zf:
        for e in entries:
            zi = zipfile.ZipInfo(e.name, date_time=stamp)
            zi.compress_type = zipfile.ZIP_DEFLATED if e.compress else zipfile.ZIP_STORED
            if e.build is not None:
                zf.writestr(zi, e.build(list(progress.missing)))
                continue
            if e.data is not None:
                zf.writestr(zi, e.data)
                progress.done += len(e.data)
                continue
            try:
                body = client.get_object(Bucket=bucket, Key=e.storage_key)["Body"]
            except ClientError:
                progress.missing.append(e.name)
                progress.done += e.size
                continue
            zi.file_size = e.size
            try:
                with zf.open(zi, "w", force_zip64=e.size > 1024**3) as dst:
                    while chunk := body.read(READ_CHUNK):
                        dst.write(chunk)
                        progress.done += len(chunk)
            finally:
                body.close()


async def store_archive(
    key: str, entries: list[Entry], heartbeat: Callable[[Progress], Awaitable[None]]
) -> tuple[str, int, Progress]:
    """Stream the archive into object storage under `key`. Returns (sha256, size, progress)."""
    from virelo.services import storage

    await storage.ensure_bucket()
    client, bucket = storage._client(), storage._bucket()
    progress = Progress()

    def run() -> tuple[str, int]:
        w = S3PartWriter(client, bucket, key)
        try:
            write_zip(client, bucket, entries, w, progress)
            return w.finish()
        except BaseException:
            w.abort()
            raise

    task = asyncio.ensure_future(asyncio.to_thread(run))
    while not task.done():
        await asyncio.wait({task}, timeout=10)
        await heartbeat(progress)
    sha, size = task.result()
    return sha, size, progress


# ---------------------------------------------------------------------------- export content


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _json(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str).encode()


def conversation_markdown(
    title: str, messages: list[dict[str, Any]], meta: dict[str, str] | None = None
) -> str:
    lines = [f"# {title or 'Conversation'}", ""]
    for k, v in (meta or {}).items():
        lines.append(f"- {k}: {v}")
    if meta:
        lines.append("")
    for m in messages:
        who = m.get("author") or ("You" if m["role"] == "user" else "Assistant")
        when = (m.get("created_at") or "")[:16].replace("T", " ")
        lines += [f"## {who}" + (f" · {when}" if when else ""), "", (m.get("content") or "").rstrip(), ""]
    return "\n".join(lines).rstrip() + "\n"


def message_json(m: Any) -> dict[str, Any]:
    return {
        "id": str(m.id),
        "role": m.role,
        "content": m.content,
        "parts": m.parts or [],
        "created_at": _iso(m.created_at),
    }


def asset_json(a: Any) -> dict[str, Any]:
    from virelo.services.files import safe_name

    return {
        "id": str(a.id),
        "name": a.name,
        "mime": a.mime,
        "kind": a.kind,
        "size_bytes": a.size_bytes,
        "sha256": a.sha256,
        "source": a.source,
        "provenance": a.provenance or {},
        "meta": a.meta or {},
        "parent_id": str(a.parent_id) if a.parent_id else None,
        "created_at": _iso(a.created_at),
        "path": f"assets/files/{a.id}/{safe_name(a.name)}",
    }


def asset_entries(assets: Iterable[Any]) -> tuple[list[dict[str, Any]], list[Entry]]:
    """The files, followed by `assets/index.json`, which leaves out any file whose object was missing."""
    index, files = [], []
    for a in assets:
        j = asset_json(a)
        index.append(j)
        files.append(
            Entry(
                j["path"], storage_key=a.storage_key, size=int(a.size_bytes), compress=should_compress(a.mime)
            )
        )

    def build(missing: list[str]) -> bytes:
        gone = set(missing)
        return _json([a for a in index if a["path"] not in gone])

    return index, [*files, Entry("assets/index.json", build=build)]


README_WORKSPACE = """This is a Virelo workspace export.

conversations/   every conversation as JSON (for re-import) and Markdown (to read)
assets/          every file in the workspace (assets/files) and its metadata (assets/index.json)
knowledge/       knowledge collections and their documents

To move this workspace to another Virelo installation, create a workspace there, open its settings and
choose "Import" with this file. Knowledge documents are re-indexed after the import.
"""

README_PERSONAL = """This is your personal data export from Virelo.

profile.json        your account
workspaces.json     the workspaces you belong to and your role in each
conversations/      conversations you started, as JSON and as Markdown
assets/             files you added or generated (assets/files) and their metadata
knowledge/          knowledge collections and documents you created (metadata)
comments.json       comments you wrote

Download links expire; ask for a new export from Settings at any time.
"""


async def personal_entries(user_id: uuid.UUID) -> tuple[list[Entry], dict[str, int]]:
    """Everything a person created, read with their own database context (row-level security applies)."""
    from sqlalchemy import select

    from virelo.collab.notifications import get_prefs
    from virelo.db import db_session
    from virelo.db.models import (
        Asset,
        Conversation,
        KnowledgeCollection,
        KnowledgeDocument,
        Message,
        User,
        Workspace,
        WorkspaceMember,
    )
    from virelo.db.models_collab import Comment

    entries: list[Entry] = []
    async with db_session(user_id) as s:
        user = await s.get(User, user_id)
        if user is None:
            raise ArchiveError("The account no longer exists.")
        prefs = await get_prefs(s, user_id)
        profile = {
            "id": str(user.id),
            "email": user.email,
            "name": user.name,
            "status": user.status.value,
            "is_superadmin": user.is_superadmin,
            "two_factor_enabled": user.totp_enabled,
            "created_at": _iso(user.created_at),
            "email_verified_at": _iso(user.email_verified_at),
            "approved_at": _iso(user.approved_at),
            "last_login_at": _iso(user.last_login_at),
            "quotas": user.quotas or {},
            "notification_preferences": prefs,
        }
        rows = (
            await s.execute(
                select(Workspace, WorkspaceMember.role, WorkspaceMember.created_at)
                .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
                .where(WorkspaceMember.user_id == user_id)
                .order_by(Workspace.created_at)
            )
        ).all()
        ws_names = {w.id: w.name for w, _, _ in rows}
        workspaces = [
            {
                "id": str(w.id),
                "name": w.name,
                "role": r.value,
                "joined_at": _iso(j),
                "created_at": _iso(w.created_at),
            }
            for w, r, j in rows
        ]
        convs = (
            await s.scalars(
                select(Conversation)
                .where(Conversation.created_by == user_id)
                .order_by(Conversation.created_at)
            )
        ).all()
        for c in convs:
            msgs = [
                message_json(m)
                for m in (
                    await s.scalars(
                        select(Message).where(Message.conversation_id == c.id).order_by(Message.seq)
                    )
                ).all()
            ]
            ws_name = ws_names.get(c.workspace_id, "")
            doc = {
                "id": str(c.id),
                "workspace": {"id": str(c.workspace_id), "name": ws_name},
                "title": c.title,
                "created_at": _iso(c.created_at),
                "updated_at": _iso(c.updated_at),
                "messages": msgs,
            }
            entries.append(Entry(f"conversations/{c.id}.json", _json(doc)))
            md = conversation_markdown(
                c.title, msgs, {"Workspace": ws_name, "Started": doc["created_at"] or ""}
            )
            entries.append(Entry(f"conversations/{c.id}.md", md.encode()))
        assets = (
            await s.scalars(select(Asset).where(Asset.created_by == user_id).order_by(Asset.created_at))
        ).all()
        index, files = asset_entries(assets)
        cols = (
            await s.scalars(select(KnowledgeCollection).where(KnowledgeCollection.created_by == user_id))
        ).all()
        docs = (
            await s.scalars(select(KnowledgeDocument).where(KnowledgeDocument.created_by == user_id))
        ).all()
        knowledge = {
            "collections": [
                {
                    "id": str(c.id),
                    "workspace_id": str(c.workspace_id),
                    "name": c.name,
                    "description": c.description,
                    "created_at": _iso(c.created_at),
                }
                for c in cols
            ],
            "documents": [
                {
                    "id": str(d.id),
                    "workspace_id": str(d.workspace_id),
                    "collection_id": str(d.collection_id),
                    "asset_id": str(d.asset_id) if d.asset_id else None,
                    "title": d.title,
                    "source_url": d.source_url,
                    "status": d.status,
                    "chunk_count": d.chunk_count,
                    "version": d.version,
                    "created_at": _iso(d.created_at),
                }
                for d in docs
            ],
        }
        comments = [
            {
                "id": str(c.id),
                "workspace_id": str(c.workspace_id),
                "target_type": c.target_type,
                "target_id": str(c.target_id),
                "message_id": str(c.message_id) if c.message_id else None,
                "parent_id": str(c.parent_id) if c.parent_id else None,
                "body": c.body,
                "created_at": _iso(c.created_at),
                "edited_at": _iso(c.edited_at),
            }
            for c in (
                await s.scalars(
                    select(Comment)
                    .where(Comment.author_id == user_id, Comment.deleted_at.is_(None))
                    .order_by(Comment.created_at)
                )
            ).all()
        ]
    stats = {
        "workspaces": len(workspaces),
        "conversations": len(convs),
        "assets": len(index),
        "asset_bytes": sum(int(a["size_bytes"]) for a in index),
        "knowledge_documents": len(knowledge["documents"]),
        "comments": len(comments),
    }
    manifest = {
        "format": PERSONAL_FORMAT,
        "version": VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "virelo_version": __version__,
        "counts": stats,
    }
    head = [
        Entry("manifest.json", _json(manifest)),
        Entry("README.txt", README_PERSONAL.encode()),
        Entry("profile.json", _json(profile)),
        Entry("workspaces.json", _json(workspaces)),
        Entry("knowledge/documents.json", _json(knowledge)),
        Entry("comments.json", _json(comments)),
    ]
    return head + entries + files, stats


async def workspace_entries(
    workspace_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[list[Entry], dict[str, int]]:
    """A whole workspace, read with the requesting user's database context."""
    from sqlalchemy import select

    from virelo.db import db_session
    from virelo.db.models import (
        Asset,
        Conversation,
        KnowledgeCollection,
        KnowledgeDocument,
        Message,
        Workspace,
    )

    entries: list[Entry] = []
    async with db_session(user_id) as s:
        ws = await s.get(Workspace, workspace_id)
        if ws is None:
            raise ArchiveError("Workspace not found.")
        convs = (
            await s.scalars(
                select(Conversation)
                .where(Conversation.workspace_id == workspace_id)
                .order_by(Conversation.created_at)
            )
        ).all()
        n_messages = 0
        for c in convs:
            msgs = [
                message_json(m)
                for m in (
                    await s.scalars(
                        select(Message).where(Message.conversation_id == c.id).order_by(Message.seq)
                    )
                ).all()
            ]
            n_messages += len(msgs)
            doc = {
                "id": str(c.id),
                "title": c.title,
                "created_at": _iso(c.created_at),
                "updated_at": _iso(c.updated_at),
                "messages": msgs,
            }
            entries.append(Entry(f"conversations/{c.id}.json", _json(doc)))
            md = conversation_markdown(
                c.title, msgs, {"Workspace": ws.name, "Started": doc["created_at"] or ""}
            )
            entries.append(Entry(f"conversations/{c.id}.md", md.encode()))
        assets = (
            await s.scalars(
                select(Asset).where(Asset.workspace_id == workspace_id).order_by(Asset.created_at)
            )
        ).all()
        index, files = asset_entries(assets)
        cols = (
            await s.scalars(
                select(KnowledgeCollection)
                .where(KnowledgeCollection.workspace_id == workspace_id)
                .order_by(KnowledgeCollection.created_at)
            )
        ).all()
        docs = (
            await s.scalars(
                select(KnowledgeDocument)
                .where(KnowledgeDocument.workspace_id == workspace_id)
                .order_by(KnowledgeDocument.created_at)
            )
        ).all()
        by_col: dict[uuid.UUID, list[dict[str, Any]]] = {}
        for d in docs:
            by_col.setdefault(d.collection_id, []).append(
                {
                    "id": str(d.id),
                    "title": d.title,
                    "source_url": d.source_url,
                    "asset_id": str(d.asset_id) if d.asset_id else None,
                    "version": d.version,
                    "meta": {k: v for k, v in (d.meta or {}).items() if k != "job_id"},
                    "created_at": _iso(d.created_at),
                }
            )
        collections = [
            {
                "id": str(c.id),
                "name": c.name,
                "description": c.description,
                "created_at": _iso(c.created_at),
                "documents": by_col.get(c.id, []),
            }
            for c in cols
        ]
        ws_name = ws.name
    stats = {
        "conversations": len(convs),
        "messages": n_messages,
        "assets": len(index),
        "asset_bytes": sum(int(a["size_bytes"]) for a in index),
        "collections": len(collections),
        "knowledge_documents": len(docs),
    }
    manifest = {
        "format": WORKSPACE_FORMAT,
        "version": VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "virelo_version": __version__,
        "workspace": {"id": str(workspace_id), "name": ws_name},
        "counts": stats,
    }
    head = [
        Entry("manifest.json", _json(manifest)),
        Entry("README.txt", README_WORKSPACE.encode()),
        Entry("knowledge/collections.json", _json(collections)),
    ]
    return head + entries + files, stats


# ---------------------------------------------------------------------------- import: validation


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class XMessage(_Model):
    role: Literal["user", "assistant"]
    content: str = Field(default="", max_length=2_000_000)
    parts: list[Any] = Field(default_factory=list, max_length=500)
    created_at: datetime | None = None


class XConversation(_Model):
    id: str = Field(max_length=64)
    title: str = Field(default="Imported conversation", max_length=300)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    messages: list[XMessage] = Field(default_factory=list, max_length=100_000)


class XAsset(_Model):
    id: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=300)
    size_bytes: int = Field(ge=0)
    sha256: str = Field(default="", max_length=64)
    source: str = Field(default="upload", max_length=20)
    provenance: dict[str, Any] = Field(default_factory=dict)
    meta: dict[str, Any] = Field(default_factory=dict)
    parent_id: str | None = Field(default=None, max_length=64)
    created_at: datetime | None = None
    path: str = Field(max_length=1000)


class XDocument(_Model):
    id: str = Field(max_length=64)
    title: str = Field(default="Untitled", max_length=300)
    source_url: str = Field(default="", max_length=2000)
    asset_id: str | None = Field(default=None, max_length=64)
    meta: dict[str, Any] = Field(default_factory=dict)


class XCollection(_Model):
    id: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    documents: list[XDocument] = Field(default_factory=list, max_length=100_000)


def _safe_member_name(name: str) -> bool:
    return not (
        name.startswith(("/", "\\"))
        or "\\" in name
        or ".." in name.split("/")
        or "\x00" in name
        or (len(name) > 1 and name[1] == ":")
    )


def validate_archive(zf: zipfile.ZipFile, max_file_bytes: int) -> dict[str, Any]:
    """Check an archive's shape and limits and return its manifest. Raises ArchiveError."""
    infos = zf.infolist()
    if len(infos) > MAX_ENTRIES:
        raise ArchiveError(f"The archive has more than {MAX_ENTRIES} entries.")
    total = compressed = json_total = conversations = 0
    for i in infos:
        if not _safe_member_name(i.filename):
            raise ArchiveError(f"Unsafe entry name in the archive: {i.filename[:100]!r}")
        if i.flag_bits & 0x1:
            raise ArchiveError("Encrypted archives can't be imported.")
        if i.compress_type not in ALLOWED_COMPRESSION:
            raise ArchiveError(f"{i.filename[:100]} uses an unsupported compression method.")
        if i.file_size > max_file_bytes:
            raise ArchiveError(f"{i.filename[:100]} is larger than this installation's file size limit.")
        if i.file_size > 1024**2 and i.file_size > MAX_RATIO * max(i.compress_size, 1):
            raise ArchiveError(f"{i.filename[:100]} is compressed suspiciously well; refusing to unpack it.")
        total += i.file_size
        compressed += i.compress_size
        if i.filename.endswith(".json"):
            json_total += i.file_size
            if i.filename.startswith("conversations/"):
                conversations += 1
    if total > MAX_TOTAL_BYTES or total > MAX_RATIO * compressed + RATIO_SLACK:
        raise ArchiveError("The archive is too large to import, or compressed suspiciously well.")
    if json_total > MAX_TOTAL_JSON_BYTES:
        raise ArchiveError("The archive's conversations and metadata are too large to import in one go.")
    if conversations > MAX_CONVERSATIONS:
        raise ArchiveError(f"The archive has more than {MAX_CONVERSATIONS} conversations.")
    try:
        manifest = read_json(zf, "manifest.json", limit=1024**2)
    except KeyError:
        raise ArchiveError("This is not a Virelo workspace export (manifest.json is missing).") from None
    if not isinstance(manifest, dict) or manifest.get("format") != WORKSPACE_FORMAT:
        if isinstance(manifest, dict) and manifest.get("format") == PERSONAL_FORMAT:
            raise ArchiveError("This is a personal data export; only workspace exports can be imported.")
        raise ArchiveError("This is not a Virelo workspace export.")
    if not isinstance(manifest.get("version"), int) or manifest["version"] > VERSION:
        raise ArchiveError(
            f"This export uses format version {manifest.get('version')}; this installation reads version "
            f"{VERSION}. Update Virelo first."
        )
    return manifest


def read_json(zf: zipfile.ZipFile, name: str, limit: int = MAX_JSON_BYTES) -> Any:
    info = zf.getinfo(name)  # KeyError if missing
    if info.file_size > limit:
        raise ArchiveError(f"{name} is too large.")
    with zf.open(info) as f:
        raw = f.read(limit + 1)
    if len(raw) > limit:
        raise ArchiveError(f"{name} is too large.")
    try:
        return json.loads(raw)
    except ValueError as e:
        raise ArchiveError(f"{name} is not valid JSON.") from e


def parse_archive(
    zf: zipfile.ZipFile,
) -> tuple[list[XConversation], list[XAsset], list[XCollection]]:
    """Read and validate the archive's JSON documents."""
    names = set(zf.namelist())
    try:
        convs = [
            XConversation.model_validate(read_json(zf, n))
            for n in sorted(names)
            if n.startswith("conversations/") and n.endswith(".json") and n.count("/") == 1
        ]
        assets = (
            [XAsset.model_validate(a) for a in read_json(zf, "assets/index.json")]
            if "assets/index.json" in names
            else []
        )
        cols = (
            [XCollection.model_validate(c) for c in read_json(zf, "knowledge/collections.json")]
            if "knowledge/collections.json" in names
            else []
        )
    except ValidationError as e:
        first = e.errors()[0]
        loc = ".".join(str(x) for x in first.get("loc", ()))
        raise ArchiveError(f"The archive has invalid data ({loc}: {first.get('msg')}).") from e
    except TypeError as e:
        raise ArchiveError("The archive has invalid data.") from e
    for a in assets:
        if a.path not in names:
            raise ArchiveError(f"The file for {a.name[:100]} is missing from the archive.")
        if zf.getinfo(a.path).file_size != a.size_bytes:
            raise ArchiveError(f"The size of {a.name[:100]} does not match its metadata.")
    return convs, assets, cols


def history_from_messages(messages: list[XMessage]) -> list[Any]:
    """Model-message history for imported conversations, so the assistant keeps their context."""
    from pydantic_ai.messages import (
        ModelMessagesTypeAdapter,
        ModelRequest,
        ModelResponse,
        TextPart,
        UserPromptPart,
    )

    out: list[Any] = []
    for m in messages:
        if not m.content:
            continue
        if m.role == "user":
            out.append(ModelRequest(parts=[UserPromptPart(content=m.content)]))
        else:
            out.append(ModelResponse(parts=[TextPart(content=m.content)]))
    return ModelMessagesTypeAdapter.dump_python(out, mode="json")


_PART_TYPES = {"tool_call", "tool_result", "thinking"}


def clean_parts(parts: list[Any]) -> list[dict[str, Any]]:
    """Keep only the display parts the web app knows how to show, with bounded sizes."""
    out = []
    for p in parts:
        if isinstance(p, dict) and p.get("type") in _PART_TYPES:
            q = {k: v for k, v in p.items() if k in ("type", "id", "name", "args", "content")}
            if len(json.dumps(q, default=str)) <= 64_000:
                out.append(q)
    return out


# ---------------------------------------------------------------------------- import: execution


def _untrusted_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """Imported metadata never names objects in this installation's storage."""
    return {k: v for k, v in meta.items() if not (k == "storage_key" or k.endswith("_storage_key"))}


@dataclass
class ImportResult:
    stats: dict[str, Any]
    document_ids: list[uuid.UUID]


def _copy_member(
    client: Any, bucket: str, zf: zipfile.ZipFile, path: str, key: str, size: int
) -> tuple[str, bytes]:
    """Copy one archive member into storage. Returns (sha256, first bytes for type sniffing)."""
    h = hashlib.sha256()
    head = b""
    if size <= INLINE_LIMIT:
        data = zf.read(path)
        client.put_object(Bucket=bucket, Key=key, Body=data, ContentType="application/octet-stream")
        return hashlib.sha256(data).hexdigest(), data[:8192]
    w = S3PartWriter(client, bucket, key)
    try:
        with zf.open(path) as src:
            while chunk := src.read(READ_CHUNK):
                if not head:
                    head = chunk[:8192]
                h.update(chunk)
                w.write(chunk)
        w.finish()
    except BaseException:
        w.abort()
        raise
    return h.hexdigest(), head


async def import_archive(
    zf: zipfile.ZipFile,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    max_file_bytes: int,
    storage_allowance: int,
    progress: Callable[[float, str], Awaitable[None]],
) -> ImportResult:
    """Import a validated workspace archive into `workspace_id` as `user_id`.

    Files are copied into storage first; then every row is inserted in one transaction, so a failed import
    leaves no half-imported workspace (copied files are deleted again).
    """
    from sqlalchemy import update

    from virelo.db import db_session
    from virelo.db.models import (
        Asset,
        Conversation,
        Job,
        KnowledgeCollection,
        KnowledgeDocument,
        Message,
        Run,
        RunStatus,
    )
    from virelo.services import storage
    from virelo.services.assets import storage_key
    from virelo.services.files import kind_of, safe_name, sniff

    manifest = validate_archive(zf, max_file_bytes)
    convs, assets, cols = await asyncio.to_thread(parse_archive, zf)
    total_bytes = sum(a.size_bytes for a in assets)
    if total_bytes > storage_allowance:
        raise ArchiveError(
            f"Importing needs {total_bytes / 1024**3:.1f} GB of storage, more than your remaining allowance."
        )
    await storage.ensure_bucket()
    client, bucket = storage._client(), storage._bucket()

    copied: list[str] = []
    new_ids: dict[str, uuid.UUID] = {}
    rows: list[dict[str, Any]] = []
    sha_mismatch = 0
    done_bytes = 0
    last = time.monotonic()
    try:
        for a in assets:
            aid = uuid.uuid4()
            key = storage_key(workspace_id, aid, a.name)
            sha, head = await asyncio.to_thread(_copy_member, client, bucket, zf, a.path, key, a.size_bytes)
            copied.append(key)
            if a.sha256 and a.sha256 != sha:
                sha_mismatch += 1
            mime = sniff(head, a.name)
            new_ids[a.id] = aid
            rows.append(
                {
                    "id": aid,
                    "src": a,
                    "key": key,
                    "sha": sha,
                    "mime": mime,
                    "kind": kind_of(mime),
                    "name": safe_name(a.name),
                }
            )
            done_bytes += a.size_bytes
            if time.monotonic() - last > 2:
                last = time.monotonic()
                await progress(
                    0.05 + 0.75 * (done_bytes / max(total_bytes, 1)), f"copying files ({len(rows)})"
                )
        await progress(0.85, "saving")
        exported_at = str(manifest.get("exported_at", ""))[:40]
        doc_ids: list[uuid.UUID] = []
        n_messages = 0
        async with db_session(user_id) as s:
            for r in rows:
                a: XAsset = r["src"]
                prov = dict(a.provenance)
                prov["imported"] = {"original_id": a.id, "exported_at": exported_at, "job_id": str(job_id)}
                s.add(
                    Asset(
                        id=r["id"],
                        workspace_id=workspace_id,
                        created_by=user_id,
                        kind=r["kind"],
                        name=r["name"],
                        mime=r["mime"],
                        size_bytes=a.size_bytes,
                        sha256=r["sha"],
                        storage_key=r["key"],
                        source=a.source if a.source in ("upload", "generated", "fetched") else "upload",
                        provenance=prov,
                        meta=_untrusted_meta(a.meta),
                        **({"created_at": a.created_at} if a.created_at else {}),
                    )
                )
            await s.flush()
            for r in rows:  # lineage, now that every parent exists
                parent = new_ids.get(r["src"].parent_id or "")
                if parent:
                    await s.execute(update(Asset).where(Asset.id == r["id"]).values(parent_id=parent))
            for c in convs:
                conv = Conversation(
                    workspace_id=workspace_id,
                    title=c.title or "Imported conversation",
                    created_by=user_id,
                    **({"created_at": c.created_at} if c.created_at else {}),
                    **(
                        {"updated_at": c.updated_at or c.created_at} if (c.updated_at or c.created_at) else {}
                    ),
                )
                s.add(conv)
                await s.flush()
                for m in c.messages:
                    s.add(
                        Message(
                            workspace_id=workspace_id,
                            conversation_id=conv.id,
                            role=m.role,
                            content=m.content,
                            parts=clean_parts(m.parts),
                            created_by=user_id if m.role == "user" else None,
                            **({"created_at": m.created_at} if m.created_at else {}),
                        )
                    )
                n_messages += len(c.messages)
                if c.messages:
                    s.add(
                        Run(
                            workspace_id=workspace_id,
                            conversation_id=conv.id,
                            kind="import",
                            status=RunStatus.succeeded,
                            model="",
                            model_messages=history_from_messages(c.messages),
                            usage={},
                            error="",
                            created_by=user_id,
                            finished_at=datetime.now(UTC),
                        )
                    )
            for col in cols:
                kc = KnowledgeCollection(
                    workspace_id=workspace_id, name=col.name, description=col.description, created_by=user_id
                )
                s.add(kc)
                await s.flush()
                for d in col.documents:
                    asset_id = new_ids.get(d.asset_id or "")
                    url = d.source_url if d.source_url.startswith(("http://", "https://")) else ""
                    if not asset_id and not url:
                        continue  # nothing left to index
                    doc = KnowledgeDocument(
                        workspace_id=workspace_id,
                        collection_id=kc.id,
                        asset_id=asset_id,
                        source_url=url,
                        title=d.title or "Untitled",
                        status="pending",
                        error="",
                        chunk_count=0,
                        version=1,
                        meta={k: v for k, v in d.meta.items() if k not in ("job_id",)},
                        created_by=user_id,
                    )
                    s.add(doc)
                    await s.flush()
                    doc_ids.append(doc.id)
            stats = {
                "conversations": len(convs),
                "messages": n_messages,
                "assets": len(rows),
                "asset_bytes": total_bytes,
                "collections": len(cols),
                "knowledge_documents": len(doc_ids),
                "sha256_mismatches": sha_mismatch,
                "source_workspace": str((manifest.get("workspace") or {}).get("name", ""))[:200],
            }
            # Recorded in the same transaction: a retried activity sees the import already happened.
            job = await s.get(Job, job_id)
            if job is not None:
                job.output = {**(job.output or {}), "imported": stats}
    except BaseException:
        for key in copied:
            with contextlib.suppress(Exception):
                await storage.delete(key)
        raise
    return ImportResult(stats=stats, document_ids=doc_ids)


def open_zip_from_storage(key: str, max_bytes: int) -> tuple[zipfile.ZipFile, Any]:
    """Download an archive to a local temporary file (ZIP needs random access). Synchronous."""
    import tempfile

    from virelo.services import storage

    tmp = tempfile.TemporaryFile()  # noqa: SIM115  (returned to the caller, who closes it)
    body = storage._client().get_object(Bucket=storage._bucket(), Key=key)["Body"]
    n = 0
    try:
        while chunk := body.read(READ_CHUNK):
            n += len(chunk)
            if n > max_bytes:
                raise ArchiveError("The archive is larger than this installation's file size limit.")
            tmp.write(chunk)
    finally:
        body.close()
    tmp.seek(0)
    try:
        return zipfile.ZipFile(tmp), tmp
    except zipfile.BadZipFile as e:
        tmp.close()
        raise ArchiveError("The file is not a ZIP archive.") from e


def zip_bytes(entries: list[Entry]) -> bytes:
    """Build an archive in memory (tests and small exports)."""
    out = io.BytesIO()
    write_zip(None, "", [e for e in entries if e.storage_key is None], out, Progress())
    return out.getvalue()
