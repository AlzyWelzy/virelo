# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/hub/build_index.py: builds an index that Virelo accepts, and skips hostile or tampered packages."""

from __future__ import annotations

import importlib.util
import io
import json
import zipfile
from pathlib import Path

import pytest

from virelo.hub import signing
from virelo.hub.archive import build_package
from virelo.hub.index import normalise_index

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "hub" / "build_index.py"
# Needs the repository checkout: scripts/ is not part of the backend image (e2e.sh runs tests there).
pytestmark = pytest.mark.skipif(not SCRIPT.is_file(), reason="scripts/hub/build_index.py not present")


def _load():
    spec = importlib.util.spec_from_file_location("build_index", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _pkg(version: str, signer=None) -> bytes:
    m = {
        "name": "demo-pack",
        "version": version,
        "licence": "MIT",
        "author": "Tester",
        "description": f"Demo {version}",
        "kinds": ["prompt_library"],
        "contents": [
            {"kind": "prompt_library", "key": "p", "name": "P", "path": "items/prompt_libraries/p.json"}
        ],
    }
    item = json.dumps({"name": "P", "slug": "p", "prompts": [{"title": "a", "text": "b"}]}).encode()
    data, _ = build_package(m, {"items/prompt_libraries/p.json": item}, signer)
    return data


def _tamper(data: bytes) -> bytes:
    zin, buf = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i in zin.infolist():
            b = zin.read(i)
            z.writestr(i, b.replace(b"Demo", b"Evil") if i.filename == "manifest.json" else b)
    return buf.getvalue()


def _slip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", "{}")
        z.writestr("../evil.txt", "x")
    return buf.getvalue()


def test_build_index(tmp_path: Path, capsys) -> None:
    mod = _load()
    priv, pub = signing.new_keypair()
    fp = signing.fingerprint(pub)
    sign = lambda mb: signing.sign_manifest(priv, mb, "Tester")
    d = tmp_path / "packages"
    d.mkdir()
    (d / "a-1.0.0.vpkg").write_bytes(_pkg("1.0.0", sign))
    (d / "a-1.1.0.vpkg").write_bytes(_pkg("1.1.0", sign))
    (d / "a-2.0.0-rc.1.vpkg").write_bytes(_pkg("2.0.0-rc.1"))
    (d / "tampered.vpkg").write_bytes(_tamper(_pkg("3.0.0", sign)))
    (d / "slip.vpkg").write_bytes(_slip())

    assert mod.main([str(tmp_path), "--name", "Test hub"]) == 0
    raw = json.loads((tmp_path / "index.json").read_text())
    err = capsys.readouterr().err
    assert "tampered.vpkg: the signature does not match" in err
    assert "slip.vpkg: unsafe path" in err

    name, packages, warnings = normalise_index(raw, "https://hub.example.org/index.json")
    assert name == "Test hub" and warnings == []
    (p,) = packages
    assert p["latest"] == "1.1.0"  # pre-releases are listed but not "latest"
    assert [v["version"] for v in p["versions"]] == ["2.0.0-rc.1", "1.1.0", "1.0.0"]
    assert p["versions"][1]["url"] == "https://hub.example.org/packages/a-1.1.0.vpkg"
    assert p["versions"][1]["signer"] == fp and p["versions"][0]["signer"] == ""
    assert (
        p["versions"][1]["sha256"]
        == __import__("hashlib").sha256((d / "a-1.1.0.vpkg").read_bytes()).hexdigest()
    )

    # Signed-only, by a given key; published_at is kept across rebuilds.
    published = p["versions"][1]["published_at"]
    assert mod.main([str(tmp_path), "--require-signed", "--signer", fp[:16], "--strict"]) == 1
    raw = json.loads((tmp_path / "index.json").read_text())
    assert [v["version"] for v in raw["packages"][0]["versions"]] == ["1.1.0", "1.0.0"]
    assert raw["packages"][0]["versions"][0]["published_at"] == published
    assert mod.main([str(tmp_path), "--signer", "abc"]) == 2
