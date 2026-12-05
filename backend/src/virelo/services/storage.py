# SPDX-License-Identifier: AGPL-3.0-or-later
"""Object storage (SeaweedFS S3 gateway, or any S3-compatible store).

Objects are private: the browser never talks to storage directly. Downloads stream through the
authenticated API, which checks workspace access first.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from virelo.config import get_settings


@lru_cache
def _client() -> Any:
    s = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=s.s3_endpoint,
        aws_access_key_id=s.s3_access_key or "virelo",
        aws_secret_access_key=s.s3_secret_key or "virelo",
        region_name="us-east-1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 5}),
    )


def _bucket() -> str:
    return get_settings().s3_bucket


@lru_cache
def _probe_client() -> Any:
    """A client for health checks: short timeouts and no retries, so a dead store fails fast."""
    s = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=s.s3_endpoint,
        aws_access_key_id=s.s3_access_key or "virelo",
        aws_secret_access_key=s.s3_secret_key or "virelo",
        region_name="us-east-1",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 1, "mode": "standard"},
            connect_timeout=3,
            read_timeout=3,
        ),
    )


async def ping() -> None:
    """Raise unless object storage answers with our credentials. A bucket that does not exist yet (fresh
    install, nothing uploaded) still proves the store is up; wrong credentials or no answer do not."""

    def run() -> None:
        try:
            _probe_client().head_bucket(Bucket=_bucket())
        except ClientError as e:
            code = str(e.response.get("Error", {}).get("Code", ""))
            status = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in ("404", "NoSuchBucket", "NotFound") or status == 404:
                return
            raise

    await asyncio.to_thread(run)


_bucket_ready = False


async def ensure_bucket() -> None:
    global _bucket_ready
    if _bucket_ready:
        return

    def run() -> None:
        c = _client()
        try:
            c.head_bucket(Bucket=_bucket())
        except ClientError:
            c.create_bucket(Bucket=_bucket())

    await asyncio.to_thread(run)
    _bucket_ready = True


async def put_bytes(key: str, data: bytes, mime: str) -> str:
    """Store bytes; returns the sha256 hex digest."""
    await ensure_bucket()
    digest = hashlib.sha256(data).hexdigest()
    await asyncio.to_thread(_client().put_object, Bucket=_bucket(), Key=key, Body=data, ContentType=mime)
    return digest


async def put_file(key: str, path: str, mime: str) -> tuple[str, int]:
    """Store a local file without reading it into memory (multipart for large files).

    Returns the sha256 hex digest and the size in bytes."""
    await ensure_bucket()

    def run() -> tuple[str, int]:
        h, n = hashlib.sha256(), 0
        with open(path, "rb") as f:
            while chunk := f.read(1024 * 1024):
                h.update(chunk)
                n += len(chunk)
        _client().upload_file(path, _bucket(), key, ExtraArgs={"ContentType": mime})
        return h.hexdigest(), n

    return await asyncio.to_thread(run)


async def get_bytes(key: str, max_bytes: int | None = None) -> bytes:
    def run() -> bytes:
        kw: dict[str, Any] = {"Bucket": _bucket(), "Key": key}
        if max_bytes:
            kw["Range"] = f"bytes=0-{max_bytes - 1}"
        return _client().get_object(**kw)["Body"].read()

    return await asyncio.to_thread(run)


async def stream(key: str, chunk: int = 1024 * 1024, byte_range: str | None = None) -> AsyncIterator[bytes]:
    kw: dict[str, Any] = {"Bucket": _bucket(), "Key": key}
    if byte_range:
        kw["Range"] = byte_range
    obj = await asyncio.to_thread(_client().get_object, **kw)
    body = obj["Body"]
    try:
        while True:
            data = await asyncio.to_thread(body.read, chunk)
            if not data:
                break
            yield data
    finally:
        body.close()


async def delete(key: str) -> None:
    await asyncio.to_thread(_client().delete_object, Bucket=_bucket(), Key=key)


# --- multipart (chunked, resumable uploads)


async def multipart_start(key: str, mime: str) -> str:
    await ensure_bucket()
    r = await asyncio.to_thread(
        _client().create_multipart_upload, Bucket=_bucket(), Key=key, ContentType=mime
    )
    return r["UploadId"]


class IntegrityError(Exception):
    """Storage did not receive exactly the bytes that were sent."""


async def multipart_put(key: str, upload_id: str, part: int, data: bytes) -> str:
    md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()
    r = await asyncio.to_thread(
        _client().upload_part, Bucket=_bucket(), Key=key, UploadId=upload_id, PartNumber=part, Body=data
    )
    etag = r["ETag"]
    # A plain part ETag is the MD5 of the stored bytes (S3, SeaweedFS, MinIO); compare when it is one.
    plain = etag.strip('"').lower()
    if len(plain) == 32 and all(c in "0123456789abcdef" for c in plain) and plain != md5:
        raise IntegrityError(f"part {part} was stored with a different checksum")
    return etag


async def object_size(key: str) -> int:
    r = await asyncio.to_thread(_client().head_object, Bucket=_bucket(), Key=key)
    return int(r["ContentLength"])


async def multipart_complete(key: str, upload_id: str, parts: dict[int, str]) -> None:
    await asyncio.to_thread(
        _client().complete_multipart_upload,
        Bucket=_bucket(),
        Key=key,
        UploadId=upload_id,
        MultipartUpload={"Parts": [{"PartNumber": n, "ETag": parts[n]} for n in sorted(parts)]},
    )


async def multipart_abort(key: str, upload_id: str) -> None:
    await asyncio.to_thread(_client().abort_multipart_upload, Bucket=_bucket(), Key=key, UploadId=upload_id)


async def sha256_of(key: str) -> tuple[str, int]:
    """Hash an object by streaming it (used after multipart uploads)."""
    h = hashlib.sha256()
    n = 0
    async for chunk in stream(key):
        h.update(chunk)
        n += len(chunk)
    return h.hexdigest(), n
