# SPDX-License-Identifier: AGPL-3.0-or-later
"""browse: the right browser-service request, fetch_url-style output, and clear errors."""

from __future__ import annotations

import json

import httpx
import pytest

from virelo.research import RESEARCH_TOOLS
from virelo.research import client as rclient
from virelo.research import tools as rtools

PAGE = {
    "final_url": "https://example.org/after-redirect",
    "status": 200,
    "title": "Example page",
    "text": "# Heading\n\nSome readable text.",
    "truncated": False,
    "links": [
        {"text": "Next page", "href": "https://example.org/next"},
        {"text": "", "href": "https://example.org/icon-only"},
        {"text": "Multi\nline   label", "href": "https://example.org/multi"},
    ],
    "screenshot_png_base64": None,
    "blocked": [],
}


def _install(monkeypatch, handler, base_url="http://browser:8000"):
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    transport = httpx.MockTransport(wrapped)
    monkeypatch.setattr(rtools, "_browser", lambda: rclient.BrowserClient(base_url, transport=transport))
    return seen


async def test_request_and_output(monkeypatch):
    seen = _install(monkeypatch, lambda r: httpx.Response(200, json=PAGE))
    out = await rtools.browse(" https://example.org/start ")

    req = seen[0]
    assert req.method == "POST" and str(req.url) == "http://browser:8000/v1/browse"
    body = json.loads(req.content)
    assert body == {
        "url": "https://example.org/start",
        "wait_ms": 0,
        "screenshot": False,
        "max_chars": 20_000,
    }

    assert out.startswith(
        "URL: https://example.org/after-redirect\nStatus: 200\nTitle: Example page\n\n# Heading\n\nSome readable text."
    )
    assert "[truncated]" not in out
    assert (
        "Links:\n- Next page: https://example.org/next\n- Multi line label: https://example.org/multi" in out
    )
    assert "icon-only" not in out  # links without text are left out
    assert "blocked" not in out


async def test_truncation_marker(monkeypatch):
    page = dict(PAGE, text="z" * 25_000, truncated=True, links=[])
    _install(monkeypatch, lambda r: httpx.Response(200, json=page))
    out = await rtools.browse("https://example.org/")
    assert out.endswith("\n\n[truncated]")
    assert out.count("z") == rtools.MAX_CHARS


async def test_blocked_requests_are_mentioned(monkeypatch):
    page = dict(PAGE, blocked=[{"url": "http://127.0.0.1/x", "reason": "private"}] * 3)
    _install(monkeypatch, lambda r: httpx.Response(200, json=page))
    out = await rtools.browse("https://example.org/")
    assert out.endswith("[3 request(s) from this page to disallowed addresses were blocked]")


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "chrome://settings",
        "example.org",
        "ftp://x.org/",
        "http://",
        "",
    ],
)
async def test_non_http_refused_without_calling_service(monkeypatch, url):
    seen = _install(monkeypatch, lambda r: httpx.Response(200, json=PAGE))
    assert await rtools.browse(url) == "Only absolute http and https URLs can be browsed."
    assert seen == []


@pytest.mark.parametrize(
    "status, detail",
    [
        (
            403,
            "http://169.254.169.254/ cannot be opened: this address is private or internal and cannot be fetched",
        ),
        (400, "only http and https URLs are allowed"),
        (415, "the URL is a file download, not a web page"),
        (502, "could not load page: net::ERR_NAME_NOT_RESOLVED"),
        (503, "browser is busy; try again shortly"),
        (504, "page did not finish within 20 s"),
    ],
)
async def test_service_errors_are_reported(monkeypatch, status, detail):
    _install(monkeypatch, lambda r: httpx.Response(status, json={"detail": detail, "blocked": []}))
    out = await rtools.browse("http://169.254.169.254/")
    assert out == f"Could not browse http://169.254.169.254/: {detail}"


async def test_validation_error_list_detail(monkeypatch):
    _install(monkeypatch, lambda r: httpx.Response(422, json={"detail": [{"loc": ["body", "url"]}]}))
    assert (await rtools.browse("https://e.org/")).endswith("browser service returned HTTP 422")


async def test_non_json_error_and_bad_payload(monkeypatch):
    _install(monkeypatch, lambda r: httpx.Response(502, text="Bad Gateway"))
    assert (await rtools.browse("https://e.org/")).endswith("browser service returned HTTP 502")
    _install(monkeypatch, lambda r: httpx.Response(200, json={"unexpected": True}))
    assert (await rtools.browse("https://e.org/")).endswith("browser service returned an unexpected response")


async def test_unreachable_and_timeout(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    _install(monkeypatch, refuse)
    assert (await rtools.browse("https://e.org/")).endswith("browser service unreachable: ConnectError")

    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    _install(monkeypatch, slow)
    assert (await rtools.browse("https://e.org/")).endswith("the browser service timed out")


async def test_base_url_from_env(monkeypatch):
    monkeypatch.setenv("VIRELO_BROWSER_URL", "http://browser.internal:8123/")
    assert rclient.BrowserClient().base_url == "http://browser.internal:8123"
    monkeypatch.delenv("VIRELO_BROWSER_URL")
    assert rclient.BrowserClient().base_url == "http://browser:8000"


def test_tools_registered_and_documented():
    assert [t.__name__ for t in RESEARCH_TOOLS] == ["web_search", "browse"]
    for tool in RESEARCH_TOOLS:
        assert "untrusted web content" in (tool.__doc__ or "")
        assert "Args:" in (tool.__doc__ or "")


def test_pydantic_ai_accepts_the_tools():
    """The signatures and docstrings must turn into valid tool schemas."""
    from pydantic_ai import Tool

    schemas = {t.__name__: Tool(t).function_schema.json_schema for t in RESEARCH_TOOLS}
    search = schemas["web_search"]
    assert search["required"] == ["query"]
    assert "enum" in json.dumps(search["properties"]["time_range"])
    assert "day" in json.dumps(search["properties"]["time_range"])
    assert schemas["browse"]["required"] == ["url"]
