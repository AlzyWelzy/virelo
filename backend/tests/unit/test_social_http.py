# SPDX-License-Identifier: AGPL-3.0-or-later
"""Social HTTP: the SSRF-safe client with its private-host allow-list, server URL checks, error
classification, link previews and public media links.

The only real sockets used are a tiny HTTP server on 127.0.0.1 started by the test itself.
"""

from __future__ import annotations

import asyncio
import base64
import os
import time

import httpx
import pytest

from virelo.config import get_settings
from virelo.security import crypto
from virelo.social import http as sh
from virelo.social import links
from virelo.social.platforms.base import PUBLISHING, PlatformError, _retry_after, call, check, jwt_expiry


@pytest.fixture
def keys(tmp_path, monkeypatch):
    (tmp_path / "master.key").write_text(base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("VIRELO_SECRETS_DIR", str(tmp_path))
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()
    yield tmp_path
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()


# ---------------------------------------------------------------------------- allow-list and server URLs


def test_normalise_private_host():
    assert sh.normalise_private_host(" Masto.LAN:8443 ") == "masto.lan:8443"
    assert sh.normalise_private_host("10.0.0.5") == "10.0.0.5"
    assert sh.normalise_private_host("[fd00::1]:443") == "fd00::1:443"
    for bad in ("", "http://x", "a b", "host:99999", "host:abc", "x/y"):
        with pytest.raises(ValueError):
            sh.normalise_private_host(bad)


def test_host_allowed():
    allowed = frozenset({"masto.lan", "10.0.0.5:8080"})
    assert sh.host_allowed("MASTO.lan", 443, allowed)
    assert sh.host_allowed("10.0.0.5", 8080, allowed)
    assert not sh.host_allowed("10.0.0.5", 80, allowed)
    assert not sh.host_allowed("other.lan", None, allowed)


async def test_check_instance_url(monkeypatch):
    resolved: list[str] = []

    async def fake_resolve(host):
        resolved.append(host)
        if host == "internal.example":
            raise ValueError("this address is private or internal and cannot be fetched")
        if host == "nowhere.example":
            raise OSError("no such host")
        return ["203.0.113.10"]

    monkeypatch.setattr(sh, "_resolve_public", fake_resolve)
    assert await sh.check_instance_url("mastodon.example/", frozenset()) == "https://mastodon.example"
    assert await sh.check_instance_url("https://m.example:8443", frozenset()) == "https://m.example:8443"
    # Allow-listed local servers may use http and are not resolved.
    allowed = frozenset({"masto.lan:8080"})
    assert await sh.check_instance_url("http://masto.lan:8080", allowed) == "http://masto.lan:8080"
    assert "masto.lan" not in resolved
    cases = {
        "http://mastodon.example": "https",
        "https://m.example/@alice": "without a path",
        "https://user:pw@m.example": "for example",
        "https://internal.example": "private or internal",
        "https://nowhere.example": "could not be resolved",
        "ftp://m.example": "for example",
    }
    for url, msg in cases.items():
        with pytest.raises(ValueError, match=msg):
            await sh.check_instance_url(url, frozenset())


# ---------------------------------------------------------------------------- the real transport


async def _tiny_server():
    async def handle(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\n\r\n{"ok":true}'
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def test_transport_refuses_private_addresses_unless_allow_listed():
    server, port = await _tiny_server()
    try:
        url = f"http://127.0.0.1:{port}/api/v1/instance"
        async with sh.client() as http:
            with pytest.raises(PlatformError) as e:
                await call(http, "GET", url, "Reading")
            assert e.value.permanent and "private address" in e.value.message
        async with sh.client(frozenset({f"127.0.0.1:{port}"})) as http:
            r = await call(http, "GET", url, "Reading")
            assert r.json() == {"ok": True}
            assert r.request.headers["user-agent"].startswith("Virelo-Social/")
    finally:
        server.close()
        await server.wait_closed()


async def test_client_never_follows_redirects():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://10.0.0.1/"})

    async with sh.client(transport_=httpx.MockTransport(handler)) as http:
        r = await http.get("https://m.example/")
    assert r.status_code == 302
    with pytest.raises(PlatformError) as e:
        check(r, "Publishing")
    assert e.value.permanent and "redirect" in e.value.message


# ---------------------------------------------------------------------------- error classification


def _resp(status: int, **kw) -> httpx.Response:
    return httpx.Response(status, request=httpx.Request("POST", "https://p.example/x"), **kw)


def test_check_classifies_errors():
    with pytest.raises(PlatformError) as e:
        check(_resp(401, json={"error": "The access token is invalid"}), "Publishing")
    assert e.value.auth and e.value.permanent and "token is invalid" in e.value.message
    with pytest.raises(PlatformError) as e:
        check(_resp(429, headers={"retry-after": "120"}), "Publishing")
    assert not e.value.permanent and e.value.retry_after == 120
    with pytest.raises(PlatformError) as e:
        check(_resp(429), "Publishing")
    assert e.value.retry_after == 60.0
    for status in (408, 500, 502, 503):
        with pytest.raises(PlatformError) as e:
            check(_resp(status), "Publishing")
        assert not e.value.permanent
    with pytest.raises(PlatformError) as e:
        check(_resp(422, json={"errors": [{"message": "Text too long"}]}), "Publishing")
    assert e.value.permanent and "Text too long" in e.value.message and e.value.status == 422
    assert check(_resp(200), "ok").status_code == 200


def test_retry_after_forms():
    assert _retry_after(_resp(429, headers={"retry-after": "30"})) == 30
    epoch = str(int(time.time()) + 100)
    assert 95 <= _retry_after(_resp(429, headers={"x-rate-limit-reset": epoch})) <= 101
    http_date = "Wed, 21 Oct 2015 07:28:00 GMT"  # in the past: no wait
    assert _retry_after(_resp(429, headers={"retry-after": http_date})) == 0.0
    assert _retry_after(_resp(429, headers={"retry-after": "soon"})) is None


async def test_call_marks_unknown_outcomes_only_for_the_final_request():
    def timeout(req):
        raise httpx.ReadTimeout("slow", request=req)

    def refused(req):
        raise httpx.ConnectError("refused", request=req)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as http:
        with pytest.raises(PlatformError) as e:
            await call(http, "POST", "https://p.example/statuses", PUBLISHING)
        assert e.value.maybe_sent and not e.value.permanent
        with pytest.raises(PlatformError) as e:
            await call(http, "POST", "https://p.example/media", "Uploading a.jpg")
        assert not e.value.maybe_sent
    async with httpx.AsyncClient(transport=httpx.MockTransport(refused)) as http:
        with pytest.raises(PlatformError) as e:
            await call(http, "POST", "https://p.example/statuses", PUBLISHING)
        assert not e.value.maybe_sent and "could not connect" in e.value.message


def test_jwt_expiry():
    payload = base64.urlsafe_b64encode(b'{"exp": 2000000000}').rstrip(b"=").decode()
    assert jwt_expiry(f"h.{payload}.s").timestamp() == 2000000000
    assert jwt_expiry("not-a-jwt") is None


# ---------------------------------------------------------------------------- link previews


def test_parse_preview():
    html = """<html><head><title>  Page   title </title>
    <meta property="og:title" content="OG title">
    <meta name="description" content="A  description">
    <meta property="og:image" content="/img/card.png">
    </head></html>"""
    p = links.parse_preview(html, "https://site.example/post/1")
    assert p == {
        "url": "https://site.example/post/1",
        "title": "OG title",
        "description": "A description",
        "image_url": "https://site.example/img/card.png",
        "site_name": "site.example",
    }
    assert (
        links.parse_preview(
            "<title>Only</title><meta property='og:image' content='javascript:x'>", "https://a.example"
        )["image_url"]
        == ""
    )
    # Broken markup never raises.
    assert links.parse_preview("<!DOCTYPE<<<<<meta", "https://a.example")["site_name"] == "a.example"


async def test_fetch_preview_follows_checked_redirects():
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        if req.url.path == "/short":
            return httpx.Response(301, headers={"location": "/long"})
        if req.url.path == "/long":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text='<meta property="og:title" content="Long">',
            )
        if req.url.path == "/loop":
            return httpx.Response(302, headers={"location": "/loop"})
        if req.url.path == "/pdf":
            return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")
        if req.url.path == "/bad-scheme":
            return httpx.Response(302, headers={"location": "file:///etc/passwd"})
        return httpx.Response(404)

    t = httpx.MockTransport(handler)
    p = await links.fetch_preview("https://s.example/short", transport=t)
    assert p["title"] == "Long" and p["url"] == "https://s.example/long"
    assert seen == ["https://s.example/short", "https://s.example/long"]
    assert (await links.fetch_preview("https://s.example/pdf", transport=t))["title"] == ""
    with pytest.raises(ValueError, match="Too many redirects"):
        await links.fetch_preview("https://s.example/loop", transport=t)
    with pytest.raises(ValueError, match="HTTP 404"):
        await links.fetch_preview("https://s.example/missing", transport=t)
    with pytest.raises(ValueError, match="can't be previewed"):
        await links.fetch_preview("https://s.example/bad-scheme", transport=t)
    with pytest.raises(ValueError, match="full http"):
        await links.fetch_preview("javascript:alert(1)", transport=t)


async def test_fetch_preview_refuses_internal_addresses():
    with pytest.raises(ValueError, match="private or internal"):
        await links.fetch_preview("http://127.0.0.1:9/")


# ---------------------------------------------------------------------------- public media links


def test_media_tokens(keys, monkeypatch):
    import uuid

    a, w = uuid.uuid4(), uuid.uuid4()
    tok = links.media_token(a, w)
    assert links.read_media_token(tok) == (a, w)
    assert str(a) not in tok  # opaque
    assert links.read_media_token(links.media_token(a, w, ttl_s=-1)) is None
    assert links.read_media_token(tok[:-2] + ("A" if tok[-2] != "A" else "B") + tok[-1]) is None
    assert links.read_media_token("x" * 500) is None
    # A token encrypted for another purpose is not a media link.
    other = base64.urlsafe_b64encode(crypto.encrypt('{"a":"x"}', "something-else")).rstrip(b"=").decode()
    assert links.read_media_token(other) is None
    monkeypatch.setenv("VIRELO_PUBLIC_URL", "https://virelo.example")
    get_settings.cache_clear()
    url = links.media_url(a, w, "my photo.jpg")
    assert url.startswith("https://virelo.example/api/social/media/") and url.endswith("/my%20photo.jpg")
