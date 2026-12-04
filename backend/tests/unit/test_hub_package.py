# SPDX-License-Identifier: AGPL-3.0-or-later
"""Community Hub: manifest validation, signing/verification and hostile archives."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import stat
import zipfile

import pytest

from virelo.hub import manifest as M
from virelo.hub.archive import Limits, PackageError, build_package, canonical_json, check_path, read_package
from virelo.hub.signing import fingerprint, new_keypair, short_fingerprint, sign_manifest, verify

AGENT = {
    "name": "Support helper",
    "slug": "support-helper",
    "description": "Answers support questions",
    "instructions": "Be kind.",
    "tools": ["calculate", "http_request"],
    "approval_tools": ["http_request"],
    "knowledge": "none",
}


def base_manifest(**over) -> dict:
    m = {
        "format": M.FORMAT,
        "name": "support-pack",
        "version": "1.2.0",
        "licence": "MIT",
        "author": "Example Org",
        "description": "Helpers for a support team",
        "kinds": ["agent"],
        "min_virelo_version": "0.1.0",
        "contents": [
            {
                "kind": "agent",
                "key": "support-helper",
                "name": "Support helper",
                "path": "items/agents/support-helper.json",
            }
        ],
    }
    m.update(over)
    return m


def files() -> dict[str, bytes]:
    return {"items/agents/support-helper.json": json.dumps(AGENT).encode()}


def make(signer=None, **over) -> bytes:
    data, _ = build_package(base_manifest(**over), files(), signer)
    return data


def raw_zip(entries: list[tuple[str | zipfile.ZipInfo, bytes]], compression=zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, body in entries:
            zf.writestr(name, body)
    return buf.getvalue()


def manifest_for(entries: dict[str, bytes], **over) -> bytes:
    m = base_manifest(**over)
    m["files"] = [
        {"path": p, "sha256": hashlib.sha256(b).hexdigest(), "size": len(b)}
        for p, b in sorted(entries.items())
    ]
    return canonical_json(m)


# ---------------------------------------------------------------------------- manifest


def test_valid_manifest_roundtrip():
    pkg = read_package(make())
    assert pkg.manifest.name == "support-pack"
    assert pkg.items[("agent", "support-helper")]["slug"] == "support-helper"
    assert pkg.signature is None


@pytest.mark.parametrize(
    ("field", "value", "needle"),
    [
        ("name", "Support Pack", "lower-case"),
        ("name", "-bad", "lower-case"),
        ("version", "1.2", "semantic version"),
        ("version", "01.2.3", "semantic version"),
        ("min_virelo_version", "latest", "semantic version"),
        ("licence", "Proprietary", "not an accepted licence"),
        ("licence", "CC-BY-5.0", "not an accepted licence"),
        ("licence", "", "licence is required"),
        ("kinds", ["agent", "automation"], "exactly the kinds"),
        ("homepage", "http://example.org", "https"),
        ("format", "virelo-package/9", "virelo-package/1"),
    ],
)
def test_manifest_rejections(field, value, needle):
    m = base_manifest(**{field: value})
    m["files"] = [{"path": "items/agents/support-helper.json", "sha256": "0" * 64, "size": 1}]
    parsed, errs = M.validate_manifest(m)
    assert parsed is None
    assert any(needle in e for e in errs), errs


def test_manifest_unknown_field_and_paths():
    m = base_manifest(extra="x")
    m["files"] = [{"path": "items/agents/support-helper.json", "sha256": "0" * 64, "size": 1}]
    assert M.validate_manifest(m)[0] is None
    m = base_manifest()
    m["contents"][0]["path"] = "items/agents/other.json"
    m["files"] = [{"path": "items/agents/other.json", "sha256": "0" * 64, "size": 1}]
    parsed, errs = M.validate_manifest(m)
    assert parsed is None and any("must be stored at" in e for e in errs)
    m = base_manifest()
    m["files"] = [
        {"path": "items/agents/support-helper.json", "sha256": "0" * 64, "size": 1},
        {"path": "scripts/run.sh", "sha256": "0" * 64, "size": 1},
    ]
    assert any("items/ or files/" in e for e in M.validate_manifest(m)[1])
    assert M.validate_manifest([1, 2])[0] is None


def test_license_spelling_and_expressions():
    m = base_manifest()
    m["license"] = m.pop("licence")
    m["files"] = [{"path": "items/agents/support-helper.json", "sha256": "0" * 64, "size": 1}]
    parsed, errs = M.validate_manifest(m)
    assert parsed is not None, errs
    assert M.licence_problem("MIT OR Apache-2.0") is None
    assert M.licence_problem("GPL-3.0-or-later AND CC-BY-SA-4.0") is None
    assert M.licence_problem("MIT OR Commercial") is not None
    assert M.licence_warnings("CC-BY-NC-4.0")
    assert not M.licence_warnings("CC-BY-4.0")


def test_semver_ordering():
    assert M.compare_versions("1.0.0", "1.0.0") == 0
    assert M.compare_versions("1.0.0-rc.1", "1.0.0") < 0
    assert M.compare_versions("1.0.0-alpha", "1.0.0-alpha.1") < 0
    assert M.compare_versions("1.0.0-alpha.2", "1.0.0-alpha.10") < 0
    assert M.compare_versions("1.10.0", "1.9.9") > 0
    assert M.compare_versions("2.0.0+build.5", "2.0.0") == 0


def test_item_schemas():
    assert M.validate_item("agent", AGENT)[0] is not None
    assert M.validate_item("agent", {**AGENT, "slug": "Bad Slug"})[0] is None
    assert M.validate_item("agent", {**AGENT, "unexpected": 1})[0] is None
    assert M.validate_item("agent", {**AGENT, "knowledge": ["handbook"]})[0] is not None
    ok = {
        "name": "Product promo",
        "slug": "promo",
        "media": "image",
        "params": {"prompt": "a cat", "width": 1024},
    }
    assert M.validate_item("studio_template", ok)[0] is not None
    assert M.validate_item("studio_template", {**ok, "params": {"x": {"nested": 1}}})[0] is None
    assert M.validate_item("studio_template", {**ok, "params": {"Bad-Key": 1}})[0] is None
    lib = {"name": "Prompts", "slug": "p", "prompts": [{"title": "Summarise", "text": "Summarise {{text}}"}]}
    assert M.validate_item("prompt_library", lib)[0] is not None
    assert M.validate_item("prompt_library", {**lib, "prompts": []})[0] is None
    k = {"name": "Handbook", "documents": [{"title": "Intro", "file": "files/knowledge/h/intro.md"}]}
    assert M.validate_item("knowledge", k)[0] is not None
    bad = {"name": "H", "documents": [{"title": "x", "file": "files/knowledge/h/run.exe"}]}
    assert M.validate_item("knowledge", bad)[0] is None
    both = {
        "name": "H",
        "documents": [{"title": "x", "file": "files/knowledge/h/a.md", "url": "https://a.b"}],
    }
    assert M.validate_item("knowledge", both)[0] is None
    assert (
        M.validate_item("knowledge", {"name": "H", "documents": [{"title": "x", "url": "ftp://a"}]})[0]
        is None
    )
    auto = {"name": "Digest", "graph": {"nodes": [], "edges": []}, "secrets": [{"name": "API_TOKEN"}]}
    assert M.validate_item("automation", auto)[0] is not None
    assert (
        M.validate_item("automation", {**auto, "secrets": [{"name": "API_TOKEN", "value": "x"}]})[0] is None
    )
    assert M.validate_item("nope", {})[0] is None


# ---------------------------------------------------------------------------- signing


def test_sign_and_verify():
    priv, pub = new_keypair()
    data = make(signer=lambda mb: sign_manifest(priv, mb, "Example Org"))
    pkg = read_package(data)
    check = verify(pkg.manifest_bytes, pkg.signature)
    assert check.status == "valid"
    assert check.fingerprint == fingerprint(pub) == hashlib.sha256(pub).hexdigest()
    assert check.publisher == "Example Org"
    assert short_fingerprint(check.fingerprint).count(":") == 7


def test_tampered_manifest_fails_verification():
    priv, _ = new_keypair()
    pkg = read_package(make(signer=lambda mb: sign_manifest(priv, mb, "x")))
    altered = pkg.manifest_bytes.replace(b"Helpers for a support team", b"Helpers for a support teaM")
    assert verify(altered, pkg.signature).status == "invalid"


def test_signature_from_other_key_or_garbage():
    priv, _ = new_keypair()
    _, other_pub = new_keypair()
    pkg = read_package(make(signer=lambda mb: sign_manifest(priv, mb, "x")))
    swapped = {**pkg.signature, "public_key": base64.b64encode(other_pub).decode()}
    assert verify(pkg.manifest_bytes, swapped).status == "invalid"
    assert verify(pkg.manifest_bytes, {**pkg.signature, "signature": "!!!"}).status == "invalid"
    assert verify(pkg.manifest_bytes, {**pkg.signature, "algorithm": "rsa"}).status == "invalid"
    assert verify(pkg.manifest_bytes, {**pkg.signature, "public_key": "AAAA"}).status == "invalid"
    assert verify(pkg.manifest_bytes, None).status == "unsigned"


def test_modified_item_is_refused_even_when_signed():
    """A valid signature covers every file through the hashes in the manifest."""
    priv, _ = new_keypair()
    data = make(signer=lambda mb: sign_manifest(priv, mb, "x"))
    zin = zipfile.ZipFile(io.BytesIO(data))
    entries = [(n, zin.read(n)) for n in zin.namelist()]
    evil = json.dumps({**AGENT, "tools": ["run_command"]}).encode()
    entries = [(n, evil if n.endswith("support-helper.json") else b) for n, b in entries]
    with pytest.raises(PackageError, match="does not match"):
        read_package(raw_zip(entries))


# ---------------------------------------------------------------------------- hostile archives


@pytest.mark.parametrize(
    "name",
    [
        "../evil.json",
        "items/../../etc/passwd",
        "/abs/path.json",
        "C:/windows.json",
        "items\\agents\\x.json",
        "items/./x.json",
        "items//x.json",
        ".hidden",
        "items/agents/\u00e9.json",
        "items/agents/a\x00b.json",
    ],
)
def test_zip_slip_names_are_refused(name):
    assert check_path(name) is not None
    entries = files()
    body = manifest_for(entries)
    with pytest.raises(PackageError):
        read_package(raw_zip([("manifest.json", body), *entries.items(), (name, b"x")]))


def test_unlisted_and_missing_files():
    entries = files()
    body = manifest_for(entries)
    with pytest.raises(PackageError, match="not listed"):
        read_package(
            raw_zip([("manifest.json", body), *entries.items(), ("files/knowledge/x/extra.md", b"x")])
        )
    with pytest.raises(PackageError, match="missing from the archive"):
        read_package(raw_zip([("manifest.json", body)]))
    with pytest.raises(PackageError, match="manifest.json is missing"):
        read_package(raw_zip(list(entries.items())))


def test_duplicate_and_case_colliding_entries():
    entries = files()
    body = manifest_for(entries)
    dup = [("manifest.json", body), *entries.items(), ("Items/agents/support-helper.json", b"{}")]
    with pytest.raises(PackageError, match="duplicate"):
        read_package(raw_zip(dup))


def test_symlink_and_encrypted_entries():
    entries = files()
    body = manifest_for(entries)
    link = zipfile.ZipInfo("files/knowledge/x/link.md")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(PackageError, match="symbolic link"):
        read_package(raw_zip([("manifest.json", body), *entries.items(), (link, b"/etc/passwd")]))
    data = bytearray(raw_zip([("manifest.json", body), *entries.items()], compression=zipfile.ZIP_STORED))
    # Set the "encrypted" flag bit on every central-directory record.
    i = data.find(b"PK\x01\x02")
    while i != -1:
        data[i + 8] |= 0x1
        i = data.find(b"PK\x01\x02", i + 4)
    with pytest.raises(PackageError, match="encrypted"):
        read_package(bytes(data))


def test_zip_bomb_ratio_is_refused_before_decompressing():
    entries = files()
    bomb = b"\0" * (8 * 1024 * 1024)  # compresses ~1000:1
    entries["files/knowledge/x/bomb.txt"] = bomb
    body = manifest_for(entries)
    with pytest.raises(PackageError, match="compression ratio"):
        read_package(raw_zip([("manifest.json", body), *entries.items()]))


def test_size_limits():
    entries = files()
    entries["files/knowledge/x/big.md"] = b"a" * 300_000
    body = manifest_for(entries)
    data = raw_zip([("manifest.json", body), *entries.items()], compression=zipfile.ZIP_STORED)
    with pytest.raises(PackageError, match="larger than"):
        read_package(data, Limits(max_package_bytes=100_000))
    with pytest.raises(PackageError, match="larger than"):
        read_package(data, Limits(max_file_bytes=200_000))
    with pytest.raises(PackageError, match="expands to more than"):
        read_package(data, Limits(max_total_bytes=250_000))
    with pytest.raises(PackageError, match="more than 2 entries"):
        read_package(data, Limits(max_entries=2))


def test_lying_header_sizes_are_caught():
    """A central directory that under-states a file's size cannot make the reader take more."""
    entries = files()
    entries["files/knowledge/x/a.md"] = b"hello world, this is longer"
    body = manifest_for(entries)
    data = bytearray(raw_zip([("manifest.json", body), *entries.items()], compression=zipfile.ZIP_STORED))
    # Patch the uncompressed size of a.md in the central directory to 5 bytes.
    name = b"files/knowledge/x/a.md"
    i = data.find(b"PK\x01\x02" + bytes(0))
    while i != -1:
        n = int.from_bytes(data[i + 28 : i + 30], "little")
        if data[i + 46 : i + 46 + n] == name:
            data[i + 24 : i + 28] = (5).to_bytes(4, "little")
        i = data.find(b"PK\x01\x02", i + 4)
    with pytest.raises(PackageError):
        read_package(bytes(data))


def test_not_a_zip_and_bad_json():
    with pytest.raises(PackageError, match="not a .vpkg"):
        read_package(b"hello")
    with pytest.raises(PackageError, match="not valid JSON"):
        read_package(raw_zip([("manifest.json", b"{nope")]))
    deep = b"[" * 100_000 + b"]" * 100_000
    with pytest.raises(PackageError):
        read_package(raw_zip([("manifest.json", deep)]))


def test_build_package_is_deterministic_and_validates():
    a, _ = build_package(base_manifest(), files())
    b, _ = build_package(base_manifest(), files())
    assert a == b
    with pytest.raises(PackageError):
        build_package(base_manifest(version="nope"), files())
