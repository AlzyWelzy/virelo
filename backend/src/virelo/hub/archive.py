# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading untrusted .vpkg archives safely, and writing them.

A package from the internet is hostile until proven otherwise. Reading refuses:

- archives larger than the package limit, with too many entries, or whose files would expand beyond the
  per-file or total limits (sizes are counted while decompressing; the zip headers are not trusted);
- zip bombs: a suspicious compression ratio is refused before anything is decompressed;
- path tricks (zip-slip): absolute paths, `..` or `.` segments, backslashes, drive letters, control or
  non-ASCII characters, duplicate names (also case-insensitively), symbolic links and encrypted entries;
- any file not listed with its sha256 and size in the manifest, and any listed file that is missing or
  differs.

Nothing is ever extracted to disk: files are read into memory within those limits.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import Any

from virelo.hub.manifest import Manifest, validate_manifest

MANIFEST = "manifest.json"
SIGNATURE = "signature.json"
ROOT_FILES = (MANIFEST, SIGNATURE)
_SAFE_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ ()+-]*(?:/[A-Za-z0-9][A-Za-z0-9._ ()+-]*)*$")
_FIXED_TIME = (1980, 1, 1, 0, 0, 0)  # deterministic archives
MiB = 1024 * 1024


@dataclass(frozen=True)
class Limits:
    max_package_bytes: int = 50 * MiB
    max_total_bytes: int = 200 * MiB
    max_file_bytes: int = 50 * MiB
    max_json_bytes: int = 2 * MiB
    max_entries: int = 1000
    max_ratio: int = 200  # uncompressed / compressed, for entries over 1 MiB


class PackageError(Exception):
    """The archive is not an acceptable package. `problems` lists every reason found."""

    def __init__(self, problems: list[str] | str) -> None:
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("; ".join(self.problems))


@dataclass
class Package:
    manifest: Manifest
    manifest_bytes: bytes
    signature: dict[str, Any] | None
    files: dict[str, bytes]
    sha256: str
    size: int
    items: dict[tuple[str, str], Any] = field(default_factory=dict)  # (kind, key) -> parsed JSON


def check_path(name: str) -> str | None:
    """A reason the entry name is unsafe, or None."""
    if not name or len(name) > 300:
        return "an entry name is empty or too long"
    if name.startswith(("/", "\\")) or "\\" in name or ":" in name:
        return f"unsafe path {name!r}"
    parts = name.rstrip("/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        return f"unsafe path {name!r}"
    if not _SAFE_PATH.match(name.rstrip("/")):
        return f"unsupported characters in path {name!r}"
    return None


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return bool(mode) and stat.S_ISLNK(mode)


def _read_capped(zf: zipfile.ZipFile, info: zipfile.ZipInfo, cap: int) -> bytes:
    """Decompress one entry, counting real bytes (a lying header cannot make us read more than `cap`)."""
    out = bytearray()
    try:
        with zf.open(info) as f:
            while True:
                chunk = f.read(64 * 1024)
                if not chunk:
                    break
                out += chunk
                if len(out) > cap or len(out) > info.file_size:
                    raise PackageError(f"{info.filename} expands beyond its declared or allowed size")
    except PackageError:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError, NotImplementedError) as e:
        raise PackageError(f"{info.filename} is damaged ({type(e).__name__})") from None
    return bytes(out)


def _json(data: bytes, what: str, limits: Limits) -> Any:
    if len(data) > limits.max_json_bytes:
        raise PackageError(f"{what} is larger than {limits.max_json_bytes // MiB} MiB")
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as e:
        raise PackageError(f"{what} is not valid JSON ({type(e).__name__})") from None


def read_package(data: bytes, limits: Limits | None = None) -> Package:
    """Validate an archive's structure, manifest and file hashes. Raises PackageError."""
    lim = limits or Limits()
    if len(data) > lim.max_package_bytes:
        raise PackageError(f"The package is larger than {lim.max_package_bytes // MiB} MiB.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError, OSError):
        raise PackageError("This is not a .vpkg package (not a zip archive).") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > lim.max_entries:
            raise PackageError(f"The package has more than {lim.max_entries} entries.")
        problems: list[str] = []
        seen: set[str] = set()
        entries: dict[str, zipfile.ZipInfo] = {}
        total = 0
        for info in infos:
            name = info.filename
            if err := check_path(name):
                problems.append(err)
                continue
            if name.lower() in seen:
                problems.append(f"duplicate entry {name!r}")
                continue
            seen.add(name.lower())
            if _is_symlink(info):
                problems.append(f"{name} is a symbolic link")
                continue
            if info.flag_bits & 0x1:
                problems.append(f"{name} is encrypted")
                continue
            if info.is_dir():
                continue
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                problems.append(f"{name} uses an unsupported compression method")
                continue
            if info.file_size > lim.max_file_bytes:
                problems.append(f"{name} is larger than {lim.max_file_bytes // MiB} MiB")
                continue
            if info.file_size > MiB and info.file_size > lim.max_ratio * max(info.compress_size, 1):
                problems.append(f"{name} has a suspicious compression ratio (possible zip bomb)")
                continue
            total += info.file_size
            entries[name] = info
        if total > lim.max_total_bytes:
            problems.append(f"The package expands to more than {lim.max_total_bytes // MiB} MiB.")
        if problems:
            raise PackageError(problems)
        if MANIFEST not in entries:
            raise PackageError("manifest.json is missing from the root of the package.")

        manifest_bytes = _read_capped(zf, entries[MANIFEST], lim.max_json_bytes)
        manifest, errs = validate_manifest(_json(manifest_bytes, "manifest.json", lim))
        if manifest is None:
            raise PackageError([f"manifest.json: {e}" for e in errs])

        signature = None
        if SIGNATURE in entries:
            raw = _json(_read_capped(zf, entries[SIGNATURE], 64 * 1024), "signature.json", lim)
            if not isinstance(raw, dict):
                raise PackageError("signature.json must be a JSON object")
            signature = raw

        listed = {f.path: f for f in manifest.files}
        for name in entries:
            if name not in ROOT_FILES and name not in listed:
                problems.append(f"{name} is in the archive but not listed in the manifest")
        for path in listed:
            if path not in entries:
                problems.append(f"{path} is listed in the manifest but missing from the archive")
        if problems:
            raise PackageError(problems)

        files: dict[str, bytes] = {}
        read_total = 0
        for path, entry in listed.items():
            body = _read_capped(zf, entries[path], min(lim.max_file_bytes, entry.size))
            read_total += len(body)
            if read_total > lim.max_total_bytes:
                raise PackageError(f"The package expands to more than {lim.max_total_bytes // MiB} MiB.")
            if len(body) != entry.size or hashlib.sha256(body).hexdigest() != entry.sha256:
                problems.append(f"{path} does not match the size or sha256 in the manifest")
                continue
            files[path] = body
        if problems:
            raise PackageError(problems)

    pkg = Package(
        manifest=manifest,
        manifest_bytes=manifest_bytes,
        signature=signature,
        files=files,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
    )
    for c in manifest.contents:
        pkg.items[(c.kind, c.key)] = _json(files[c.path], c.path, lim)
    return pkg


def canonical_json(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def build_package(
    manifest: dict[str, Any], files: dict[str, bytes], signer: Any | None = None
) -> tuple[bytes, dict[str, Any]]:
    """Write a package. `manifest` gets its `files` list filled in; `signer(manifest_bytes)` returns the
    signature document (or None for an unsigned package). Returns (archive bytes, final manifest)."""
    m = dict(manifest)
    m["files"] = [
        {"path": p, "sha256": hashlib.sha256(b).hexdigest(), "size": len(b)} for p, b in sorted(files.items())
    ]
    parsed, errs = validate_manifest(m)
    if parsed is None:
        raise PackageError(errs)
    manifest_bytes = canonical_json(m)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:

        def put(name: str, body: bytes) -> None:
            info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(info, body)

        put(MANIFEST, manifest_bytes)
        if signer is not None:
            sig = signer(manifest_bytes)
            if sig:
                put(SIGNATURE, canonical_json(sig))
        for p, b in sorted(files.items()):
            put(p, b)
    return buf.getvalue(), m
