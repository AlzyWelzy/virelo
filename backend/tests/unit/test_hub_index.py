# SPDX-License-Identifier: AGPL-3.0-or-later
"""Community Hub indexes: format, normalisation and the SSRF-safe fetch path (httpx.MockTransport)."""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from virelo.agents import tools as net
from virelo.hub import index

SHA = "a" * 64


def idx(**over) -> dict:
    doc = {
        "format": index.INDEX_FORMAT,
        "name": "Example hub",
        "packages": [
            {
                "name": "support-pack",
                "description": "Support helpers",
                "author": "Example",
                "licence": "MIT",
                "kinds": ["agent", "nonsense"],
                "versions": [
                    {
                        "version": "1.0.0",
                        "url": "packages/support-pack-1.0.0.vpkg",
                        "sha256": SHA,
                        "size": 10,
                    },
                    {"version": "1.10.0", "url": "packages/support-pack-1.10.0.vpkg", "sha256": SHA},
                    {"version": "2.0.0-rc.1", "url": "packages/support-pack-2.0.0-rc.1.vpkg", "sha256": SHA},
                ],
            }
        ],
    }
    doc.update(over)
    return doc


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    """Host names in these tests resolve to a public address; IP literals keep the real check."""

    async def resolve(host: str) -> list[str]:
        if host.replace(".", "").isdigit():
            return await net._resolve_public(host)
        if host.endswith(".internal"):
            raise ValueError("this address is private or internal and cannot be fetched")
        return ["93.184.215.14"]

    monkeypatch.setattr(index, "_resolve", resolve)


def test_normalise_resolves_urls_and_picks_latest_stable():
    name, pkgs, warnings = index.normalise_index(idx(), "https://hub.example.org/index.json")
    assert name == "Example hub" and not warnings
    p = pkgs[0]
    assert p["latest"] == "1.10.0"  # pre-releases are listed but not "latest"
    assert [v["version"] for v in p["versions"]] == ["2.0.0-rc.1", "1.10.0", "1.0.0"]
    assert p["versions"][1]["url"] == "https://hub.example.org/packages/support-pack-1.10.0.vpkg"
    assert p["kinds"] == ["agent"]


def test_normalise_skips_bad_entries_but_keeps_good_ones():
    doc = idx()
    doc["packages"] += [
        {"name": "Bad Name", "versions": [{"version": "1.0.0", "url": "x.vpkg", "sha256": SHA}]},
        {
            "name": "closed",
            "licence": "Proprietary",
            "versions": [{"version": "1.0.0", "url": "x", "sha256": SHA}],
        },
        {
            "name": "plain-http",
            "versions": [{"version": "1.0.0", "url": "http://evil/x.vpkg", "sha256": SHA}],
        },
        {"name": "support-pack", "versions": [{"version": "9.0.0", "url": "y", "sha256": SHA}]},
        {"name": "no-hash", "versions": [{"version": "1.0.0", "url": "y"}]},
        "garbage",
    ]
    _, pkgs, warnings = index.normalise_index(doc, "https://hub.example.org/index.json")
    assert [p["name"] for p in pkgs] == ["support-pack"]
    assert pkgs[0]["latest"] == "1.10.0"  # the duplicate entry was ignored
    assert len(warnings) == 6


def test_normalise_rejects_other_documents():
    with pytest.raises(index.FetchError):
        index.normalise_index({"packages": []}, "https://x/")
    with pytest.raises(index.FetchError):
        index.normalise_index([], "https://x/")
    with pytest.raises(index.FetchError):
        index.normalise_index({"format": index.INDEX_FORMAT}, "https://x/")


def test_check_index_url():
    assert index.check_index_url("https://hub.example.org/index.json") is None
    assert index.check_index_url("http://hub.example.org/index.json")
    assert index.check_index_url("file:///etc/passwd")
    assert index.check_index_url("https://user:pw@hub.example.org/")
    assert index.check_index_url("https:///nohost")


async def test_fetch_ok_with_conditional_headers():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(req.headers)
        if req.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, json=idx(), headers={"etag": '"v1"'})

    t = httpx.MockTransport(handler)
    got = await index.fetch("https://hub.example.org/index.json", max_bytes=1 << 20, transport=t)
    assert got.status == 200 and got.etag == '"v1"' and json.loads(got.body)["name"] == "Example hub"
    assert seen["user-agent"].startswith("Virelo-Hub/")
    again = await index.fetch(
        "https://hub.example.org/index.json", max_bytes=1 << 20, etag='"v1"', transport=t
    )
    assert again.status == 304


async def test_fetch_refuses_private_addresses_and_plain_http():
    t = httpx.MockTransport(lambda r: httpx.Response(200, json=idx()))
    for url in ("https://127.0.0.1/index.json", "https://10.1.2.3/i.json", "https://db.internal/i.json"):
        with pytest.raises(index.FetchError, match="private or internal"):
            await index.fetch(url, max_bytes=1 << 20, transport=t)
    with pytest.raises(index.FetchError, match="https"):
        await index.fetch("http://hub.example.org/index.json", max_bytes=1 << 20, transport=t)


async def test_fetch_redirects_are_checked_too():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "hub.example.org":
            return httpx.Response(302, headers={"location": "https://169.254.169.254/latest/meta-data"})
        return httpx.Response(200, text="secret")

    with pytest.raises(index.FetchError, match="private or internal"):
        await index.fetch(
            "https://hub.example.org/i.json", max_bytes=1 << 20, transport=httpx.MockTransport(handler)
        )

    def to_http(req: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"location": "http://hub.example.org/i.json"})

    with pytest.raises(index.FetchError, match="https"):
        await index.fetch(
            "https://hub.example.org/i.json", max_bytes=1 << 20, transport=httpx.MockTransport(to_http)
        )

    def loop(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/again"})

    with pytest.raises(index.FetchError, match="redirects"):
        await index.fetch(
            "https://hub.example.org/i.json", max_bytes=1 << 20, transport=httpx.MockTransport(loop)
        )


async def test_fetch_size_cap_and_errors():
    big = httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 5000))
    with pytest.raises(index.FetchError, match="larger than"):
        await index.fetch("https://hub.example.org/i.json", max_bytes=1000, transport=big)
    declared = httpx.MockTransport(
        lambda r: httpx.Response(200, headers={"content-length": "999999"}, content=b"x")
    )
    with pytest.raises(index.FetchError, match="larger than"):
        await index.fetch("https://hub.example.org/i.json", max_bytes=1000, transport=declared)
    with pytest.raises(index.FetchError, match="HTTP 404"):
        await index.fetch(
            "https://hub.example.org/i.json",
            max_bytes=1000,
            transport=httpx.MockTransport(lambda r: httpx.Response(404)),
        )

    def boom(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(index.FetchError, match="Could not fetch"):
        await index.fetch(
            "https://hub.example.org/i.json", max_bytes=1000, transport=httpx.MockTransport(boom)
        )


async def test_fetch_package_checks_sha256():
    body = b"PK-not-really"
    t = httpx.MockTransport(lambda r: httpx.Response(200, content=body))
    good = hashlib.sha256(body).hexdigest()
    assert (
        await index.fetch_package("https://hub.example.org/p.vpkg", good, max_bytes=1000, transport=t) == body
    )
    with pytest.raises(index.FetchError, match="sha256"):
        await index.fetch_package("https://hub.example.org/p.vpkg", "b" * 64, max_bytes=1000, transport=t)


def test_find_version():
    _, pkgs, _ = index.normalise_index(idx(), "https://hub.example.org/")
    assert index.find_version(pkgs, "support-pack", None)["version"]["version"] == "1.10.0"
    assert index.find_version(pkgs, "support-pack", "1.0.0")["version"]["version"] == "1.0.0"
    assert index.find_version(pkgs, "support-pack", "3.0.0") is None
    assert index.find_version(pkgs, "other", None) is None


async def test_real_transport_refuses_private_literal():
    """The production transport pins connections to checked public addresses."""
    with pytest.raises(index.FetchError):
        await index.fetch("https://127.0.0.1:9/index.json", max_bytes=1000)
