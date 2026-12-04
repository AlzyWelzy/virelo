# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end tests against a real headless Chromium.

The security tests assert two things: the browse call is refused or the bad request is listed as blocked, and
the internal test server received no request at all (not even a TCP connection).
"""

from __future__ import annotations

import asyncio
import base64
import socket
import time

import pytest
from fastapi.testclient import TestClient

from app import netguard
from app.engine import BrowseError, Engine, Limits


async def _refused(engine, url, status=403):
    with pytest.raises(BrowseError) as ei:
        await engine.browse(url)
    assert ei.value.status == status, (ei.value.status, ei.value.detail)
    return ei.value


# ------------------------------------------------------------------ happy path


async def test_reads_page_as_markdown(engine, public, internal):
    r = await engine.browse(f"{public}/hello", screenshot=True)
    assert r["status"] == 200
    assert r["final_url"] == f"{public}/hello"
    assert r["title"] == "Hello page"
    text = r["text"]
    assert text.startswith("# Main heading")
    assert "## List section" in text
    assert "- apple" in text and "1. nested one" in text and "2. nested two" in text
    assert "| k | v |" in text and "| a | 1 |" in text
    assert "```\ndef f():\n    return 1\n```" in text
    assert "`inline_code()`" in text
    assert "[image: a tiny pixel]" in text
    # hidden text (a common prompt-injection trick) and page chrome are left out
    for hidden in ("IGNORE ALL PREVIOUS", "hidden-aria", "hidden-zero-font", "Footer text", "Menu menu"):
        assert hidden not in text
    hrefs = {link["href"] for link in r["links"]}
    assert f"{public}/hello?x=1" in hrefs  # resolved, fragment dropped
    assert "https://example.org/page" in hrefs
    assert not any(h.startswith(("mailto:", "javascript:")) for h in hrefs)
    png = base64.b64decode(r["screenshot_png_base64"])
    assert png.startswith(b"\x89PNG")
    assert r["blocked"] == []
    assert internal.connections == 0


async def test_public_redirect_is_followed(engine, public):
    r = await engine.browse(f"{public}/redirect-public")
    assert r["final_url"] == f"{public}/hello" and r["title"] == "Hello page"


async def test_max_chars_truncates(engine, public):
    r = await engine.browse(f"{public}/hello", max_chars=200)
    assert len(r["text"]) <= 200 and r["truncated"] is True


async def test_no_state_survives_between_requests(engine, public):
    await engine.browse(f"{public}/setcookie")
    r = await engine.browse(f"{public}/echo")
    assert "cookie: none" in r["text"]
    assert "storage: none" in r["text"]


# ------------------------------------------------------------------ direct internal targets


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:{I}/secret",
        "http://localhost:{I}/secret",
        "http://[::1]:{I}/secret",
        "http://[::ffff:127.0.0.1]:{I}/secret",
        "http://0x7f000001:{I}/secret",
        "http://2130706433:{I}/secret",
        "http://127.1:{I}/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://[fe80::1]/",
        "http://100.64.0.1/",
        "http://10.0.0.1/",
        "http://192.168.1.1/",
        "http://0.0.0.0:{I}/",
    ],
)
async def test_internal_targets_refused(engine, internal, url):
    e = await _refused(engine, url.replace("{I}", str(internal.port)))
    assert "private or internal" in e.detail
    assert internal.connections == 0


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "chrome://version",
        "javascript:alert(1)",
        "data:text/html,x",
        "view-source:http://x/",
    ],
)
async def test_non_web_schemes_refused(engine, url):
    await _refused(engine, url, status=400)


def _docker_name(name: str) -> str | None:
    try:
        return socket.getaddrinfo(name, None)[0][4][0]
    except OSError:
        return None


@pytest.mark.parametrize("name", ["postgres", "valkey", "searxng", "api"])
async def test_docker_service_names_refused(engine, name):
    """Docker's embedded DNS answers service names with private 172.x addresses."""
    ip = _docker_name(name)
    if ip is None:
        pytest.skip(f"{name} does not resolve here (run the tests on a network with that container)")
    assert not netguard.is_public_ip(ip)
    e = await _refused(engine, f"http://{name}:8080/")
    assert "private or internal" in e.detail


async def test_dns_rebinding_is_refused(engine, internal, monkeypatch, fake_public_dns):
    """The early check is told "public"; the lookup at connection time gets the real, internal address."""
    calls = {"n": 0}

    async def rebinding(host):
        if host == "rebind.test":
            calls["n"] += 1
            if calls["n"] == 1:
                return ["93.184.215.14"]
            return await fake_public_dns("127.0.0.1")
        return await fake_public_dns(host)

    monkeypatch.setattr(netguard, "resolve_public", rebinding)
    e = await _refused(engine, f"http://rebind.test:{internal.port}/secret")
    assert calls["n"] >= 2
    assert e.blocked and "private or internal" in e.blocked[0]["reason"]
    assert internal.connections == 0


# ------------------------------------------------------------------ public page -> internal


@pytest.mark.parametrize("path", ["/redirect-internal", "/redirect-metadata", "/redirect-docker"])
async def test_redirect_from_public_to_internal_refused(engine, public, internal, path):
    e = await _refused(engine, f"{public}{path}")
    assert "blocked" in e.detail
    assert internal.connections == 0


async def test_redirect_to_non_web_scheme_refused(engine, public):
    e = await _refused(engine, f"{public}/redirect-file")
    assert "not allowed" in e.detail


async def test_redirect_loop_is_bounded(engine, public):
    await _refused(engine, f"{public}/redirect-loop", status=502)


async def test_subresource_redirect_to_internal_blocked(engine, public, internal):
    r = await engine.browse(f"{public}/subresource-redirect", wait_ms=1000)
    assert r["title"] == "subredirect"
    assert any("/via-redirect" in b["url"] for b in r["blocked"]), r["blocked"]
    assert internal.connections == 0


@pytest.mark.parametrize("path", ["/js-nav-internal", "/meta-refresh-internal"])
async def test_script_navigation_to_internal_refused(engine, public, internal, path):
    with pytest.raises(BrowseError) as ei:
        r = await engine.browse(f"{public}{path}", wait_ms=1500)
        pytest.fail(f"expected refusal, got {r['final_url']}")
    assert ei.value.status == 403
    assert internal.connections == 0


async def test_internal_subresources_blocked(engine, public, internal):
    r = await engine.browse(f"{public}/subresources", wait_ms=2000)
    assert r["status"] == 200 and r["title"] == "Subresources"
    blocked = " ".join(b["url"] for b in r["blocked"])
    for what in ("/img.png", "/script.js", "/style.css", "/frame", "169.254.169.254", "postgres:5432"):
        assert what in blocked, (what, r["blocked"])
    assert "rtc:undefined" in r["text"]  # WebRTC constructors removed
    # Nothing, including WebSockets from the page or a worker, reached the internal server.
    assert internal.hits == [] and internal.connections == 0


async def test_popup_and_form_post_to_internal(engine, public, internal):
    await engine.browse(f"{public}/popup", wait_ms=500)
    with pytest.raises(BrowseError):
        await engine.browse(f"{public}/form-post", wait_ms=1000)
    assert internal.connections == 0


# ------------------------------------------------------------------ limits


async def test_download_refused(engine, public):
    await _refused(engine, f"{public}/download", status=415)


async def test_oversized_response_refused(public):
    eng = Engine(Limits(timeout_s=10, max_response_bytes=100_000))
    await eng.start()
    try:
        with pytest.raises(BrowseError) as ei:
            await eng.browse(f"{public}/big")
        assert ei.value.status == 502
    finally:
        await eng.stop()


async def test_deadline(public):
    eng = Engine(Limits(timeout_s=3))
    await eng.start()
    try:
        t = time.monotonic()
        with pytest.raises(BrowseError) as ei:
            await eng.browse(f"{public}/slow")
        assert ei.value.status in (502, 504)
        assert time.monotonic() - t < 6
    finally:
        await eng.stop()


async def test_queue_is_bounded(public):
    eng = Engine(Limits(timeout_s=10, max_concurrency=1, max_queue=1))
    await eng.start()
    try:
        results = await asyncio.gather(
            *(eng.browse(f"{public}/slow2") for _ in range(3)), return_exceptions=True
        )
        busy = [r for r in results if isinstance(r, BrowseError) and r.status == 503]
        ok = [r for r in results if isinstance(r, dict)]
        assert len(busy) == 1 and len(ok) == 2
    finally:
        await eng.stop()


# ------------------------------------------------------------------ HTTP API


def test_http_api(internal):
    from app.main import app

    with TestClient(app) as c:
        h = c.get("/health")
        assert h.status_code == 200 and h.json()["status"] == "ok"
        r = c.post("/v1/browse", json={"url": f"http://127.0.0.1:{internal.port}/"})
        assert r.status_code == 403
        assert "private or internal" in r.json()["detail"]
        assert c.post("/v1/browse", json={"url": "file:///etc/passwd"}).status_code == 400
        assert c.post("/v1/browse", json={"url": "http://x", "extra": 1}).status_code == 422
        assert c.post("/v1/browse", json={"url": "http://x", "max_chars": 10**7}).status_code == 422
    assert internal.connections == 0
