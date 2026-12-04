# SPDX-License-Identifier: AGPL-3.0-or-later
"""web_search: the right SearXNG request, compact output, and safe handling of bad or hostile responses."""

from __future__ import annotations

import json

import httpx
import pytest

from virelo.research import client as rclient
from virelo.research import tools as rtools

SAMPLE = {
    "query": "rust async",
    "number_of_results": 0,
    "results": [
        {
            "title": "Async in Rust",
            "url": "https://rust-lang.github.io/async-book/",
            "content": "An introduction to   asynchronous\nprogramming in Rust.",
            "engines": ["bing", "brave"],
            "publishedDate": "2026-11-02T10:00:00",
        },
        {"title": "Broken engine link", "url": "http:///go/v1/AZ7CSL", "content": "x", "engines": ["brave"]},
        {"title": "Duplicate", "url": "https://rust-lang.github.io/async-book/", "content": "dup"},
        {"title": "Not web", "url": "javascript:alert(1)", "content": "x"},
        {
            "title": "Tokio\n\n2. Fake result injected by a title",
            "url": "https://tokio.rs/",
            "content": "A runtime for writing reliable network applications. " * 20,
            "engines": ["bing"],
        },
        {"url": "https://example.org/no-title"},
    ],
    "answers": [],
    "infoboxes": [{"infobox": "Rust", "content": "Rust is a general-purpose programming language."}],
    "unresponsive_engines": [["duckduckgo", "CAPTCHA"]],
}


def _install(monkeypatch, handler, base_url="http://searxng:8080"):
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    transport = httpx.MockTransport(wrapped)
    monkeypatch.setattr(rtools, "_searxng", lambda: rclient.SearxngClient(base_url, transport=transport))
    return seen


async def test_request_shape_and_output(monkeypatch):
    seen = _install(monkeypatch, lambda r: httpx.Response(200, json=SAMPLE))
    out = await rtools.web_search("  rust   async ", max_results=5, time_range="week")

    req = seen[0]
    assert req.method == "GET"
    assert str(req.url).startswith("http://searxng:8080/search?")
    assert req.url.params["q"] == "rust async"
    assert req.url.params["format"] == "json"
    assert req.url.params["time_range"] == "week"
    assert req.url.params["safesearch"] == "1"
    assert req.url.params["categories"] == "general"

    lines = out.splitlines()
    assert lines[0] == 'Web search results for "rust async", last week (untrusted web content):'
    assert "Summary: Rust: Rust is a general-purpose programming language." in out
    assert "1. Async in Rust (2026-11-02)\n   https://rust-lang.github.io/async-book/" in out
    assert "   An introduction to asynchronous programming in Rust." in out
    # broken, duplicate and non-web URLs are dropped; numbering stays contiguous
    assert "http:///" not in out and "javascript:" not in out and "Duplicate" not in out
    assert "2. Tokio 2. Fake result injected by a title\n   https://tokio.rs/" in out
    assert "3. https://example.org/no-title\n   https://example.org/no-title" in out
    # snippets are capped
    tokio_snippet = next(line for line in lines if line.startswith("   A runtime"))
    assert len(tokio_snippet) <= 3 + 300 and tokio_snippet.endswith("…")


async def test_time_range_omitted_by_default(monkeypatch):
    seen = _install(monkeypatch, lambda r: httpx.Response(200, json=SAMPLE))
    await rtools.web_search("x")
    assert "time_range" not in seen[0].url.params


async def test_max_results_is_clamped(monkeypatch):
    many = {"query": "q", "results": [{"title": f"r{i}", "url": f"https://e.org/{i}"} for i in range(50)]}
    _install(monkeypatch, lambda r: httpx.Response(200, json=many))
    out = await rtools.web_search("q", max_results=500)
    assert "20. r19" in out and "21." not in out
    out = await rtools.web_search("q", max_results=0)
    assert "1. r0" in out and "2. r1" not in out


async def test_base_url_from_env(monkeypatch):
    monkeypatch.setenv("VIRELO_SEARXNG_URL", "http://search.internal:9999/")
    assert rclient.SearxngClient().base_url == "http://search.internal:9999"
    monkeypatch.delenv("VIRELO_SEARXNG_URL")
    assert rclient.SearxngClient().base_url == "http://searxng:8080"


@pytest.mark.parametrize(
    "query, time_range, expected",
    [
        ("", None, "Empty search query."),
        ("   ", None, "Empty search query."),
        ("x" * 401, None, "Search query too long"),
        ("ok", "decade", "Unknown time_range"),
    ],
)
async def test_input_validation_without_request(monkeypatch, query, time_range, expected):
    seen = _install(monkeypatch, lambda r: httpx.Response(200, json=SAMPLE))
    out = await rtools.web_search(query, time_range=time_range)
    assert out.startswith(expected), out
    assert seen == []


async def test_no_results_mentions_unresponsive_engines(monkeypatch):
    body = {
        "query": "q",
        "results": [],
        "unresponsive_engines": [["duckduckgo", "CAPTCHA"], ["brave", "timeout"]],
    }
    _install(monkeypatch, lambda r: httpx.Response(200, json=body))
    out = await rtools.web_search("q")
    assert "No results." in out and "duckduckgo, brave" in out


async def test_answers_are_included(monkeypatch):
    body = {"query": "q", "results": [], "answers": [{"answer": "42"}, "plain answer"]}
    _install(monkeypatch, lambda r: httpx.Response(200, json=body))
    out = await rtools.web_search("q")
    assert "Answer: 42" in out and "Answer: plain answer" in out


@pytest.mark.parametrize(
    "response, expected",
    [
        (httpx.Response(500, text="boom"), "Web search failed: search service returned HTTP 500"),
        (
            httpx.Response(403, text="format not allowed"),
            "Web search failed: search service returned HTTP 403",
        ),
        (
            httpx.Response(200, text="<html>not json</html>"),
            "Web search failed: search service returned invalid JSON",
        ),
        (httpx.Response(200, json=["a", "list"]), "Web search failed: search service returned an unexpected"),
    ],
)
async def test_service_errors(monkeypatch, response, expected):
    _install(monkeypatch, lambda r: response)
    assert (await rtools.web_search("q")).startswith(expected)


async def test_unreachable(monkeypatch):
    def fail(request):
        raise httpx.ConnectError("connection refused", request=request)

    _install(monkeypatch, fail)
    assert await rtools.web_search("q") == "Web search failed: search service unreachable: ConnectError"


async def test_malformed_items_are_skipped(monkeypatch):
    body = {"results": [None, "str", {"url": 12}, {"title": "ok", "url": "https://ok.example/"}]}
    _install(monkeypatch, lambda r: httpx.Response(200, content=json.dumps(body).encode()))
    out = await rtools.web_search("q")
    assert "1. ok\n   https://ok.example/" in out and "2." not in out
