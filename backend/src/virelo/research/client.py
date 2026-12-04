# SPDX-License-Identifier: AGPL-3.0-or-later
"""Async clients for Virelo's internal research services.

- `SearxngClient` queries the self-hosted SearXNG instance (`services/searxng`) through its JSON API.
- `BrowserClient` asks the sandboxed browser service (`services/browser`) to open a page.

Both talk only to their fixed internal base URL (from the environment), never to an address supplied by the
model; the browser service enforces its own public-address-only rules for the pages it opens. Proxy
environment variables are ignored and redirects are not followed.
"""

from __future__ import annotations

import os
import re
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, ValidationError

TimeRange = Literal["day", "week", "month", "year"]
TIME_RANGES: tuple[str, ...] = ("day", "week", "month", "year")

USER_AGENT = "Virelo/0.1 (+self-hosted AI assistant)"


def searxng_url() -> str:
    return os.environ.get("VIRELO_SEARXNG_URL", "http://searxng:8080").rstrip("/")


def browser_url() -> str:
    return os.environ.get("VIRELO_BROWSER_URL", "http://browser:8000").rstrip("/")


def _clean(s: object, limit: int) -> str:
    """Collapse whitespace (so a result cannot fake extra lines of output) and cap length."""
    text = re.sub(r"\s+", " ", str(s or "")).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _http(base_url: str, timeout: float, transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=httpx.Timeout(timeout),
        transport=transport,
        trust_env=False,
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT},
    )


# ---------------------------------------------------------------------------- search


class SearchError(Exception):
    """SearXNG could not be reached or returned something unusable."""


class SearchResult(BaseModel):
    title: str
    url: str
    snippet: str = ""
    published: str | None = None
    engines: list[str] = Field(default_factory=list)


class SearchResponse(BaseModel):
    query: str
    results: list[SearchResult]
    answers: list[str] = Field(default_factory=list)
    infobox: str | None = None
    unresponsive_engines: list[str] = Field(default_factory=list)


def _usable_url(url: str) -> bool:
    try:
        p = urlsplit(url)
    except ValueError:
        return False
    # Some engines occasionally return relative redirect links (".../go/v1/..."), which SearXNG turns into
    # "http:///go/v1/..."; drop anything without a host.
    return p.scheme in ("http", "https") and bool(p.hostname)


class SearxngClient:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or searxng_url()).rstrip("/")
        self.timeout = timeout
        self.transport = transport

    async def search(
        self,
        query: str,
        *,
        max_results: int = 8,
        time_range: TimeRange | None = None,
        categories: str = "general",
        safesearch: int = 1,
    ) -> SearchResponse:
        params: dict[str, str | int] = {
            "q": query,
            "format": "json",
            "categories": categories,
            "safesearch": safesearch,
        }
        if time_range is not None:
            if time_range not in TIME_RANGES:
                raise ValueError(f"time_range must be one of {', '.join(TIME_RANGES)}")
            params["time_range"] = time_range
        try:
            async with _http(self.base_url, self.timeout, self.transport) as c:
                r = await c.get("/search", params=params, headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            raise SearchError(f"search service unreachable: {type(e).__name__}") from None
        if r.status_code != 200:
            raise SearchError(f"search service returned HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError:
            raise SearchError("search service returned invalid JSON") from None
        if not isinstance(data, dict):
            raise SearchError("search service returned an unexpected response")

        results: list[SearchResult] = []
        seen: set[str] = set()
        for item in data.get("results") or []:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not _usable_url(url) or url in seen:
                continue
            seen.add(url)
            published = item.get("publishedDate") or item.get("pubdate")
            results.append(
                SearchResult(
                    title=_clean(item.get("title") or url, 200),
                    url=url[:2048],
                    snippet=_clean(item.get("content"), 300),
                    published=str(published)[:10] if published else None,
                    engines=[str(e) for e in item.get("engines") or []][:5],
                )
            )
            if len(results) >= max_results:
                break

        answers = []
        for a in data.get("answers") or []:
            text = a.get("answer") if isinstance(a, dict) else a
            if text:
                answers.append(_clean(text, 300))
        infobox = None
        for box in data.get("infoboxes") or []:
            if isinstance(box, dict) and box.get("content"):
                infobox = _clean(f"{box.get('infobox', '')}: {box['content']}", 500)
                break
        unresponsive = [
            str(u[0]) if isinstance(u, (list, tuple)) and u else str(u)
            for u in data.get("unresponsive_engines") or []
        ]
        return SearchResponse(
            query=str(data.get("query") or query),
            results=results,
            answers=answers[:3],
            infobox=infobox,
            unresponsive_engines=unresponsive,
        )


# ---------------------------------------------------------------------------- browser


class BrowserError(Exception):
    """The browser service refused the URL or could not load the page."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class Link(BaseModel):
    text: str
    href: str


class BlockedRequest(BaseModel):
    url: str
    reason: str


class Page(BaseModel):
    final_url: str
    status: int
    title: str = ""
    text: str = ""
    truncated: bool = False
    links: list[Link] = Field(default_factory=list)
    screenshot_png_base64: str | None = None
    blocked: list[BlockedRequest] = Field(default_factory=list)


class BrowserClient:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # The service itself caps a page at ~20 s, plus up to 30 s waiting in its queue.
        self.base_url = (base_url or browser_url()).rstrip("/")
        self.timeout = timeout
        self.transport = transport

    async def browse(
        self, url: str, *, wait_ms: int = 0, screenshot: bool = False, max_chars: int = 20_000
    ) -> Page:
        payload = {"url": url, "wait_ms": wait_ms, "screenshot": screenshot, "max_chars": max_chars}
        try:
            async with _http(self.base_url, self.timeout, self.transport) as c:
                r = await c.post("/v1/browse", json=payload)
        except httpx.TimeoutException:
            raise BrowserError(504, "the browser service timed out") from None
        except httpx.HTTPError as e:
            raise BrowserError(502, f"browser service unreachable: {type(e).__name__}") from None
        try:
            data = r.json()
        except ValueError:
            data = None
        if r.status_code != 200:
            detail = data.get("detail") if isinstance(data, dict) else None
            if not isinstance(detail, str):  # FastAPI validation errors carry a list here
                detail = f"browser service returned HTTP {r.status_code}"
            raise BrowserError(r.status_code, _clean(detail, 300))
        try:
            return Page.model_validate(data)
        except ValidationError:
            raise BrowserError(502, "browser service returned an unexpected response") from None
