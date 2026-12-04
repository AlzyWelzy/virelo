#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build a static Virelo Community Hub index (index.json) from a folder of .vpkg packages.

Anyone can host a hub: put packages in a folder, run this script, and serve the folder over https
(GitHub Pages, Codeberg Pages, GitLab Pages or any web server). There is no central Virelo service.

    python3 scripts/hub/build_index.py packages/ --name "My hub" --out packages/index.json

Each package is opened with the same limits Virelo applies on import (no absolute or `..` paths,
no symlinks, size and compression-ratio caps, every file listed in the manifest with a matching
sha256). Signatures are verified when the `cryptography` package is installed (pip install
cryptography); use --require-signed to refuse unsigned or unverifiable packages and --signer to
accept only your own key(s).

Only the Python standard library is required. When run inside a Virelo checkout whose backend
dependencies are installed, the backend's own package reader is used as well, so the index only
lists packages that Virelo itself would accept.

Package URLs in the index are relative to the index, so the folder can be moved or mirrored.
Existing entries are kept for versions whose files are still present (their published_at stays).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import stat
import sys
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

INDEX_FORMAT = "virelo-hub-index/1"
PACKAGE_FORMAT = "virelo-package/1"
SIGNATURE_FORMAT = "virelo-signature/1"
KINDS = {
    "agent",
    "automation",
    "studio_template",
    "video_template",
    "brand_kit",
    "prompt_library",
    "knowledge",
}

MAX_PACKAGE = 50 * 1024 * 1024
MAX_TOTAL = 200 * 1024 * 1024
MAX_ENTRIES = 1000
MAX_RATIO = 200
NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)
SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._ -]{1,120}$")


class Invalid(Exception):
    pass


# ---------------------------------------------------------------------------- reading a package


def _check_path(name: str) -> None:
    if not name or len(name) > 300 or name.startswith("/") or "\\" in name or ":" in name:
        raise Invalid(f"unsafe path {name!r}")
    for seg in name.split("/"):
        if seg in ("", ".", "..") or not SAFE_SEGMENT.match(seg):
            raise Invalid(f"unsafe path {name!r}")


def _read(zf: zipfile.ZipFile, info: zipfile.ZipInfo, cap: int) -> bytes:
    out = bytearray()
    try:
        with zf.open(info) as f:
            while chunk := f.read(65536):
                out += chunk
                if len(out) > cap:
                    raise Invalid(f"{info.filename} is larger than allowed")
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError) as e:
        raise Invalid(f"{info.filename} is damaged ({e})") from e
    return bytes(out)


def read_package(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    if len(data) > MAX_PACKAGE:
        raise Invalid(f"larger than {MAX_PACKAGE // (1024 * 1024)} MiB")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise Invalid("not a zip archive") from e
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise Invalid("too many files")
        entries: dict[str, zipfile.ZipInfo] = {}
        seen: set[str] = set()
        total = 0
        for i in infos:
            if i.is_dir():
                continue
            _check_path(i.filename)
            if i.filename.lower() in seen:
                raise Invalid(f"duplicate entry {i.filename}")
            seen.add(i.filename.lower())
            if stat.S_ISLNK(i.external_attr >> 16):
                raise Invalid(f"{i.filename} is a symbolic link")
            if i.flag_bits & 0x1:
                raise Invalid(f"{i.filename} is encrypted")
            if i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise Invalid(f"{i.filename} uses an unsupported compression method")
            if i.file_size > 1024 * 1024 and i.file_size > MAX_RATIO * max(i.compress_size, 1):
                raise Invalid(f"{i.filename} is compressed suspiciously well (zip bomb?)")
            total += i.file_size
            if total > MAX_TOTAL:
                raise Invalid("the unpacked size is too large")
            entries[i.filename] = i
        if "manifest.json" not in entries:
            raise Invalid("manifest.json is missing")
        manifest_bytes = _read(zf, entries["manifest.json"], 2 * 1024 * 1024)
        try:
            manifest = json.loads(manifest_bytes)
        except ValueError as e:
            raise Invalid(f"manifest.json is not valid JSON ({e})") from e
        signature = None
        if "signature.json" in entries:
            try:
                signature = json.loads(_read(zf, entries["signature.json"], 64 * 1024))
            except ValueError as e:
                raise Invalid("signature.json is not valid JSON") from e
        if not isinstance(manifest, dict):
            raise Invalid("manifest.json must be an object")
        listed = {}
        for f in manifest.get("files") or []:
            if not isinstance(f, dict) or not isinstance(f.get("path"), str):
                raise Invalid("manifest 'files' entries need a path")
            listed[f["path"]] = f
        for name in entries:
            if name in ("manifest.json", "signature.json"):
                continue
            if name not in listed:
                raise Invalid(f"{name} is not listed in the manifest")
        for p, f in listed.items():
            if p not in entries:
                raise Invalid(f"{p} is listed in the manifest but missing")
            body = _read(zf, entries[p], max(int(f.get("size") or 0), 0) + 1)
            if len(body) != f.get("size") or hashlib.sha256(body).hexdigest() != f.get("sha256"):
                raise Invalid(f"{p} does not match its sha256/size in the manifest")
    return {
        "manifest": manifest,
        "manifest_bytes": manifest_bytes,
        "signature": signature,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }


def check_manifest(m: dict[str, Any]) -> None:
    if m.get("format", PACKAGE_FORMAT) != PACKAGE_FORMAT:
        raise Invalid(f"not a {PACKAGE_FORMAT} package")
    if not isinstance(m.get("name"), str) or not NAME_RE.match(m["name"]):
        raise Invalid("invalid package name")
    for key in ("version", "min_virelo_version"):
        if not isinstance(m.get(key, "0.1.0"), str) or not SEMVER_RE.match(m.get(key, "0.1.0")):
            raise Invalid(f"{key} is not a semantic version")
    licence = m.get("licence") or m.get("license")
    if not isinstance(licence, str) or not licence.strip():
        raise Invalid("a licence is required")
    if not m.get("author"):
        raise Invalid("an author is required")
    kinds = m.get("kinds")
    if not isinstance(kinds, list) or not kinds or not set(kinds) <= KINDS:
        raise Invalid("kinds must list known package kinds")
    if not m.get("contents"):
        raise Invalid("the package has no contents")


def check_with_backend(path: Path) -> None:
    """Full validation with Virelo's own reader, when the backend is importable."""
    try:
        from virelo.hub.archive import PackageError
        from virelo.hub.archive import read_package as virelo_read
    except Exception:
        return
    try:
        virelo_read(path.read_bytes())
    except PackageError as e:
        raise Invalid("; ".join(e.problems[:3])) from e


def verify_signature(manifest_bytes: bytes, sig: Any) -> tuple[str, str]:
    """(status, fingerprint); status is unsigned, valid, invalid or unchecked (no cryptography)."""
    if sig is None:
        return "unsigned", ""
    if (
        not isinstance(sig, dict)
        or sig.get("format") != SIGNATURE_FORMAT
        or sig.get("algorithm") != "ed25519"
    ):
        return "invalid", ""
    try:
        public_raw = base64.b64decode(str(sig.get("public_key", "")), validate=True)
        signature = base64.b64decode(str(sig.get("signature", "")), validate=True)
    except ValueError:
        return "invalid", ""
    if len(public_raw) != 32 or len(signature) != 64:
        return "invalid", ""
    fp = hashlib.sha256(public_raw).hexdigest()
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return "unchecked", fp
    try:
        Ed25519PublicKey.from_public_bytes(public_raw).verify(signature, manifest_bytes)
    except (InvalidSignature, ValueError):
        return "invalid", fp
    return "valid", fp


# ---------------------------------------------------------------------------- the index


def _semver_key(v: str) -> tuple:
    m = SEMVER_RE.match(v)
    if not m:
        return (0, 0, 0, 0, ())
    pre = m.group(4)
    pre_key = tuple((0, int(x), "") if x.isdigit() else (1, 0, x) for x in pre.split(".")) if pre else ()
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0 if pre else 1, pre_key)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")  # noqa: UP017 (runs on Python 3.9)


def build(args: argparse.Namespace) -> int:
    root = Path(args.folder).resolve()
    out = Path(args.out).resolve() if args.out else root / "index.json"
    if not root.is_dir():
        print(f"error: {root} is not a folder", file=sys.stderr)
        return 2
    try:
        rel_base = out.parent
        root.relative_to(rel_base)
    except ValueError:
        print(
            "error: the packages must be inside the folder that holds index.json (URLs are relative)",
            file=sys.stderr,
        )
        return 2

    previous: dict[tuple[str, str], str] = {}
    if out.exists():
        try:
            old = json.loads(out.read_text("utf-8"))
            for p in old.get("packages", []):
                for v in p.get("versions", []):
                    previous[(p.get("name"), v.get("version"))] = v.get("published_at", "")
        except (OSError, ValueError, AttributeError):
            pass

    allowed = {s.lower().replace(":", "") for s in args.signer or []}
    if any(len(a) < 16 or not re.fullmatch(r"[0-9a-f]+", a) for a in allowed):
        print("error: --signer needs at least 16 hex characters of the fingerprint", file=sys.stderr)
        return 2
    packages: dict[str, dict[str, Any]] = {}
    problems = 0
    unchecked = False
    for path in sorted(root.rglob("*.vpkg")):
        label = path.relative_to(root)
        try:
            pkg = read_package(path)
            m = pkg["manifest"]
            check_manifest(m)
            check_with_backend(path)
            status, fp = verify_signature(pkg["manifest_bytes"], pkg["signature"])
            unchecked = unchecked or status == "unchecked"
            if status == "invalid":
                raise Invalid("the signature does not match the manifest")
            if args.require_signed and status != "valid":
                raise Invalid(
                    "not signed" if status == "unsigned" else "signature not checked (install cryptography)"
                )
            if allowed and not any(fp.startswith(a) for a in allowed):
                raise Invalid(f"signed by {fp[:16] or 'nobody'}, not by an allowed --signer")
        except (Invalid, OSError) as e:
            problems += 1
            print(f"skip {label}: {e}", file=sys.stderr)
            continue
        name, version = m["name"], m["version"]
        entry = packages.setdefault(
            name,
            {
                "name": name,
                "description": "",
                "author": "",
                "licence": "",
                "kinds": [],
                "keywords": [],
                "homepage": "",
                "versions": [],
            },
        )
        if any(v["version"] == version for v in entry["versions"]):
            problems += 1
            print(f"skip {label}: {name} {version} appears twice", file=sys.stderr)
            continue
        entry["versions"].append(
            {
                "version": version,
                "url": PurePosixPath(*path.relative_to(rel_base).parts).as_posix(),
                "sha256": pkg["sha256"],
                "size": pkg["size"],
                "min_virelo_version": m.get("min_virelo_version", "0.1.0"),
                "signer": fp,
                "published_at": previous.get((name, version)) or _now(),
                "_meta": m,
            }
        )
        print(
            f"ok   {label}: {name} {version} ({'signed ' + fp[:16] if fp else 'unsigned'}{', signature not checked' if status == 'unchecked' else ''})"
        )

    for entry in packages.values():
        entry["versions"].sort(key=lambda v: _semver_key(v["version"]), reverse=True)
        stable = [v for v in entry["versions"] if "-" not in v["version"]] or entry["versions"]
        m = stable[0]["_meta"]  # describe the package by its newest stable version
        entry.update(
            description=str(m.get("description", ""))[:4000],
            author=str(m.get("author", ""))[:200],
            licence=str(m.get("licence") or m.get("license") or ""),
            kinds=list(m.get("kinds", [])),
            keywords=[str(k)[:40] for k in (m.get("keywords") or [])][:20],
            homepage=str(m.get("homepage", ""))[:500],
        )
        for v in entry["versions"]:
            v.pop("_meta")

    index = {
        "format": INDEX_FORMAT,
        "name": args.name or root.name,
        "description": args.description or "",
        "generated_at": _now(),
        "packages": [packages[k] for k in sorted(packages)],
    }
    out.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", "utf-8")
    print(f"wrote {out} with {len(packages)} package(s); {problems} skipped")
    if unchecked:
        print(
            "warning: signatures were not verified because the 'cryptography' package is not installed "
            "(pip install cryptography). Virelo still verifies every signature on import.",
            file=sys.stderr,
        )
    return 1 if problems and args.strict else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("folder", help="folder with .vpkg files (searched recursively)")
    ap.add_argument("--out", help="where to write index.json (default: <folder>/index.json)")
    ap.add_argument("--name", help="index name shown in Virelo")
    ap.add_argument("--description", help="index description")
    ap.add_argument(
        "--require-signed", action="store_true", help="skip packages without a verified signature"
    )
    ap.add_argument(
        "--signer",
        action="append",
        metavar="FINGERPRINT",
        help="only accept packages signed by this key (repeatable; at least the first 16 hex characters)",
    )
    ap.add_argument("--strict", action="store_true", help="exit with status 1 if any package was skipped")
    return build(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
