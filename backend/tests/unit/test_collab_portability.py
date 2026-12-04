# SPDX-License-Identifier: AGPL-3.0-or-later
"""Export archives: streaming into multipart storage, and validation of untrusted archives on import."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile

import pytest

from virelo.collab import portability as pt


class FakeBody:
    def __init__(self, data: bytes) -> None:
        self._f = io.BytesIO(data)
        self.closed = False

    def read(self, n: int = -1) -> bytes:
        return self._f.read(n)

    def close(self) -> None:
        self.closed = True


class FakeS3:
    """Just enough of the boto3 S3 client for multipart uploads and reads."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.uploads: dict[str, dict[int, bytes]] = {}
        self.aborted: list[str] = []

    def create_multipart_upload(self, Bucket, Key, ContentType):
        uid = f"up-{len(self.uploads)}"
        self.uploads[uid] = {}
        return {"UploadId": uid}

    def upload_part(self, Bucket, Key, UploadId, PartNumber, Body):
        self.uploads[UploadId][PartNumber] = Body
        return {"ETag": f'"{PartNumber}"'}

    def complete_multipart_upload(self, Bucket, Key, UploadId, MultipartUpload):
        parts = self.uploads.pop(UploadId)
        numbers = [p["PartNumber"] for p in MultipartUpload["Parts"]]
        assert numbers == sorted(parts)
        self.objects[Key] = b"".join(parts[n] for n in numbers)

    def abort_multipart_upload(self, Bucket, Key, UploadId):
        self.aborted.append(UploadId)
        self.uploads.pop(UploadId, None)

    def get_object(self, Bucket, Key, **kw):
        from botocore.exceptions import ClientError

        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": FakeBody(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[Key] = Body


def test_part_writer_splits_and_hashes():
    s3 = FakeS3()
    w = pt.S3PartWriter(s3, "b", "k", part_size=10)
    data = bytes(range(256)) * 3
    for i in range(0, len(data), 7):
        w.write(data[i : i + 7])
    sha, size = w.finish()
    assert s3.objects["k"] == data and size == len(data)
    assert sha == hashlib.sha256(data).hexdigest()


def test_part_writer_empty_archive_still_completes():
    s3 = FakeS3()
    w = pt.S3PartWriter(s3, "b", "k", part_size=10)
    w.finish()
    assert s3.objects["k"] == b""


def test_write_zip_streams_objects_and_records_missing():
    s3 = FakeS3()
    blob = b"\x89PNG" + b"x" * 5000
    s3.objects["ws/a/pic.png"] = blob
    entries = [
        pt.Entry("manifest.json", b'{"format": "x"}'),
        pt.Entry("assets/files/1/pic.png", storage_key="ws/a/pic.png", size=len(blob), compress=False),
        pt.Entry("assets/files/2/gone.txt", storage_key="ws/a/gone.txt", size=3),
    ]
    w = pt.S3PartWriter(s3, "b", "out.zip", part_size=1024)
    progress = pt.Progress()
    pt.write_zip(s3, "b", entries, w, progress)
    w.finish()
    zf = zipfile.ZipFile(io.BytesIO(s3.objects["out.zip"]))
    assert zf.read("assets/files/1/pic.png") == blob
    assert zf.getinfo("assets/files/1/pic.png").compress_type == zipfile.ZIP_STORED
    assert zf.getinfo("manifest.json").compress_type == zipfile.ZIP_DEFLATED
    assert "assets/files/2/gone.txt" not in zf.namelist()
    assert progress.missing == ["assets/files/2/gone.txt"] and progress.fraction == 1.0


def test_should_compress():
    assert not pt.should_compress("image/png") and not pt.should_compress("application/zip")
    assert pt.should_compress("text/markdown") and pt.should_compress("application/json")


# ---------------------------------------------------------------------------- import validation


def _archive(files: dict[str, bytes], manifest: dict | None = None) -> zipfile.ZipFile:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if manifest is not None:
            zf.writestr("manifest.json", json.dumps(manifest))
        for name, data in files.items():
            zf.writestr(name, data)
    buf.seek(0)
    return zipfile.ZipFile(buf)


GOOD = {"format": pt.WORKSPACE_FORMAT, "version": 1, "workspace": {"name": "W"}}


def _valid_files() -> dict[str, bytes]:
    md = b"# Notes\nhello"
    return {
        "conversations/c1.json": json.dumps(
            {
                "id": "c1",
                "title": "Hello",
                "created_at": "2026-01-02T03:04:05+00:00",
                "messages": [
                    {"role": "user", "content": "hi", "parts": []},
                    {
                        "role": "assistant",
                        "content": "hello",
                        "parts": [
                            {"type": "tool_call", "id": "t", "name": "calc", "args": {}},
                            {"type": "evil"},
                        ],
                    },
                ],
            }
        ).encode(),
        "conversations/c1.md": b"# Hello",
        "assets/index.json": json.dumps(
            [
                {
                    "id": "a1",
                    "name": "notes.md",
                    "size_bytes": len(md),
                    "sha256": "",
                    "path": "assets/files/a1/notes.md",
                }
            ]
        ).encode(),
        "assets/files/a1/notes.md": md,
        "knowledge/collections.json": json.dumps(
            [{"id": "k1", "name": "K", "documents": [{"id": "d1", "title": "Notes", "asset_id": "a1"}]}]
        ).encode(),
    }


def test_valid_archive_parses():
    zf = _archive(_valid_files(), GOOD)
    assert pt.validate_archive(zf, 10**9)["workspace"]["name"] == "W"
    convs, assets, cols = pt.parse_archive(zf)
    assert [c.title for c in convs] == ["Hello"] and len(convs[0].messages) == 2
    assert assets[0].name == "notes.md" and cols[0].documents[0].asset_id == "a1"
    assert pt.clean_parts(convs[0].messages[1].parts) == [
        {"type": "tool_call", "id": "t", "name": "calc", "args": {}}
    ]


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        (None, "manifest.json is missing"),
        ({"format": pt.PERSONAL_FORMAT, "version": 1}, "personal data export"),
        ({"format": "something-else", "version": 1}, "not a Virelo workspace export"),
        ({"format": pt.WORKSPACE_FORMAT, "version": 99}, "Update Virelo first"),
    ],
)
def test_bad_manifests(manifest, message):
    with pytest.raises(pt.ArchiveError, match=message):
        pt.validate_archive(_archive({}, manifest), 10**9)


@pytest.mark.parametrize("name", ["../etc/passwd", "/abs.txt", "a\\b.txt", "C:/x.txt", "a/../../b"])
def test_unsafe_names_refused(name):
    with pytest.raises(pt.ArchiveError, match="Unsafe entry name"):
        pt.validate_archive(_archive({name: b"x"}, GOOD), 10**9)


def test_zip_bomb_refused():
    with pytest.raises(pt.ArchiveError, match="compressed suspiciously well"):
        pt.validate_archive(_archive({"assets/files/x/zeros.bin": b"\0" * (5 * 1024**2)}, GOOD), 10**9)


def test_many_small_bombs_refused_as_a_whole(monkeypatch):
    monkeypatch.setattr(pt, "RATIO_SLACK", 0)
    files = {f"assets/files/{i}/zeros.bin": b"\0" * (500 * 1024) for i in range(20)}
    with pytest.raises(pt.ArchiveError, match="compressed suspiciously well"):
        pt.validate_archive(_archive(files, GOOD), 10**9)


def test_unsupported_compression_and_encryption_refused():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps(GOOD))
        zf.writestr("x.txt", b"x" * 100, compress_type=zipfile.ZIP_BZIP2)
    with pytest.raises(pt.ArchiveError, match="unsupported compression"):
        pt.validate_archive(zipfile.ZipFile(io.BytesIO(buf.getvalue())), 10**9)
    zf = _archive({"x.txt": b"x"}, GOOD)
    zf.getinfo("x.txt").flag_bits |= 0x1
    with pytest.raises(pt.ArchiveError, match="Encrypted"):
        pt.validate_archive(zf, 10**9)


def test_json_volume_and_conversation_count_bounded(monkeypatch):
    monkeypatch.setattr(pt, "MAX_TOTAL_JSON_BYTES", 100)
    with pytest.raises(pt.ArchiveError, match="too large to import in one go"):
        pt.validate_archive(_archive(_valid_files(), GOOD), 10**9)
    monkeypatch.setattr(pt, "MAX_TOTAL_JSON_BYTES", 10**9)
    monkeypatch.setattr(pt, "MAX_CONVERSATIONS", 2)
    files = {f"conversations/c{i}.json": b"{}" for i in range(3)}
    with pytest.raises(pt.ArchiveError, match="more than 2 conversations"):
        pt.validate_archive(_archive(files, GOOD), 10**9)


def test_imported_meta_never_names_storage_objects():
    meta = {"storage_key": "ws/other/x", "thumb_storage_key": "ws/other/y", "duration_s": 3, "key": "C"}
    assert pt._untrusted_meta(meta) == {"duration_s": 3, "key": "C"}


def test_file_over_limit_refused():
    with pytest.raises(pt.ArchiveError, match="file size limit"):
        pt.validate_archive(_archive({"big.txt": b"x" * 2000}, GOOD), 1000)


def test_size_mismatch_and_missing_file_refused():
    files = _valid_files()
    files["assets/files/a1/notes.md"] = b"different length!"
    with pytest.raises(pt.ArchiveError, match="does not match"):
        pt.parse_archive(_archive(files, GOOD))
    files = _valid_files()
    del files["assets/files/a1/notes.md"]
    with pytest.raises(pt.ArchiveError, match="missing from the archive"):
        pt.parse_archive(_archive(files, GOOD))


def test_invalid_data_refused():
    files = _valid_files()
    files["conversations/c1.json"] = json.dumps(
        {"id": "c1", "messages": [{"role": "system", "content": "x"}]}
    ).encode()
    with pytest.raises(pt.ArchiveError, match="invalid data"):
        pt.parse_archive(_archive(files, GOOD))
    files["conversations/c1.json"] = b"not json"
    with pytest.raises(pt.ArchiveError, match="not valid JSON"):
        pt.parse_archive(_archive(files, GOOD))


def test_history_round_trips_through_pydantic_ai():
    from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelRequest, ModelResponse

    msgs = [
        pt.XMessage(role="user", content="What is 2+2?"),
        pt.XMessage(role="assistant", content="4"),
        pt.XMessage(role="assistant", content=""),
    ]
    history = ModelMessagesTypeAdapter.validate_python(pt.history_from_messages(msgs))
    assert isinstance(history[0], ModelRequest) and isinstance(history[1], ModelResponse)
    assert len(history) == 2 and history[1].parts[0].content == "4"


def test_markdown_rendering():
    md = pt.conversation_markdown(
        "Trip",
        [
            {"role": "user", "content": "Plan it", "created_at": "2026-01-02T03:04:05+00:00"},
            {"role": "assistant", "content": "Sure.\n"},
        ],
        {"Workspace": "Team"},
    )
    assert md.startswith("# Trip\n\n- Workspace: Team\n")
    assert "## You · 2026-01-02 03:04\n\nPlan it" in md and "## Assistant\n\nSure." in md


def test_zip_bytes_helper_round_trip():
    data = pt.zip_bytes([pt.Entry("a.txt", b"hello"), pt.Entry("skip", storage_key="x", size=1)])
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == ["a.txt"]


def test_asset_index_leaves_out_missing_objects():
    import uuid
    from types import SimpleNamespace

    def asset(name: str, key: str, data: bytes) -> SimpleNamespace:
        return SimpleNamespace(id=uuid.uuid4(), name=name, mime="text/plain", kind="document", size_bytes=len(data),
                               sha256=hashlib.sha256(data).hexdigest(), source="upload", provenance=None, meta=None,
                               parent_id=None, created_at=None, storage_key=key)  # fmt: skip

    s3 = FakeS3()
    s3.objects["ws/kept.txt"] = b"kept"
    kept, gone = asset("kept.txt", "ws/kept.txt", b"kept"), asset("gone.txt", "ws/gone.txt", b"gone")
    index, entries = pt.asset_entries([kept, gone])
    assert len(index) == 2 and entries[-1].name == "assets/index.json"
    w = pt.S3PartWriter(s3, "b", "out.zip", part_size=1024)
    pt.write_zip(s3, "b", [pt.Entry("manifest.json", json.dumps(GOOD).encode()), *entries], w, pt.Progress())
    w.finish()
    zf = zipfile.ZipFile(io.BytesIO(s3.objects["out.zip"]))
    written = json.loads(zf.read("assets/index.json"))
    assert [a["name"] for a in written] == ["kept.txt"]
    # The archive is self-consistent, so an import accepts it.
    _, assets, _ = pt.parse_archive(zf)
    assert [a.name for a in assets] == ["kept.txt"]
