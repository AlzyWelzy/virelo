# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hub indexes: static index.json files that anyone can host (GitHub Pages, a git forge, any web server).

    {"format": "virelo-hub-index/1", "name": "…", "description": "…", "generated_at": "…",
     "packages": [{"name", "description", "author", "licence", "kinds", "keywords", "homepage",
                   "versions": [{"version", "url", "sha256", "size", "min_virelo_version",
                                 "signer", "published_at"}]}]}

`url` may be relative to the index. Indexes and packages are fetched only over HTTPS, through the SSRF-safe
transport of agents/tools.py: every connection is pinned to an address that was checked to be public, so an
index cannot make Virelo reach internal services, also not through redirects or DNS rebinding. Sizes are
capped while reading, and a package's sha256 must match the index before it is even opened.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Annotated, Any
from urllib.parse import urljoin, urlparse

import httpcore
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from virelo.agents import tools as net
from virelo.hub.manifest import KINDS, NAME_RE, SHA256_RE, compare_versions, licence_problem, parse_semver

INDEX_FORMAT = "virelo-hub-index/1"
MAX_PACKAGES = 2000
MAX_VERSIONS = 50
USER_AGENT = "Virelo-Hub/1 (self-hosted)"

# Patched in tests; resolves and checks a host name (raises ValueError for private/internal addresses).
_resolve = net._resolve_public


class FetchError(Exception):
    pass


def _reason(e: BaseException) -> str:
    """A short, readable cause for a failed download (no internal details)."""
    import socket

    if isinstance(e, socket.gaierror) or "gaierror" in type(e).__name__.lower():
        return "the host name could not be resolved"
    if isinstance(e, (httpx.TimeoutException, TimeoutError)):
        return "the server did not answer in time"
    if isinstance(e, (httpx.ConnectError, httpcore.ConnectError, ConnectionError)):
        return "could not connect to the server"
    if isinstance(e, httpx.HTTPError):
        return "the connection failed"
    return type(e).__name__


def check_index_url(url: str) -> str | None:
    """A reason the URL can't be a Hub index (or package) location, or None."""
    p = urlparse(url)
    if p.scheme != "https":
        return "Hub indexes and packages must be served over https://."
    if not p.hostname:
        return "The URL has no host name."
    if p.username or p.password:
        return "URLs with credentials are not allowed."
    if len(url) > 2000:
        return "The URL is too long."
    return None


class _Loose(BaseModel):
    model_config = ConfigDict(extra="ignore")


class IndexVersion(_Loose):
    version: str = Field(max_length=64)
    url: str = Field(min_length=1, max_length=2000)
    sha256: str = Field(pattern=SHA256_RE.pattern)
    size: int = Field(default=0, ge=0)
    min_virelo_version: str = Field(default="0.1.0", max_length=64)
    signer: str = Field(default="", max_length=64)
    published_at: str = Field(default="", max_length=40)

    @field_validator("version", "min_virelo_version")
    @classmethod
    def _semver(cls, v: str) -> str:
        parse_semver(v)
        return v


class IndexPackage(_Loose):
    name: str = Field(max_length=64)
    description: str = Field(default="", max_length=4000)
    author: str = Field(default="", max_length=200)
    licence: str = Field(default="", max_length=200)
    kinds: list[str] = Field(default_factory=list, max_length=len(KINDS))
    keywords: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=20)
    homepage: str = Field(default="", max_length=500)
    versions: list[IndexVersion] = Field(min_length=1, max_length=MAX_VERSIONS)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError("invalid package name")
        return v

    @field_validator("kinds")
    @classmethod
    def _kinds(cls, v: list[str]) -> list[str]:
        return [k for k in v if k in KINDS]


def normalise_index(raw: Any, base_url: str) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Validate an index document. Returns (index name, packages, warnings). Bad entries are skipped, not
    fatal: one broken package must not hide the rest of a community index."""
    if not isinstance(raw, dict):
        raise FetchError("The index is not a JSON object.")
    if raw.get("format") != INDEX_FORMAT:
        raise FetchError(f"Not a Virelo Hub index (expected format {INDEX_FORMAT!r}).")
    entries = raw.get("packages")
    if not isinstance(entries, list):
        raise FetchError("The index has no 'packages' list.")
    warnings: list[str] = []
    if len(entries) > MAX_PACKAGES:
        warnings.append(f"Only the first {MAX_PACKAGES} packages are shown.")
        entries = entries[:MAX_PACKAGES]
    out: dict[str, dict[str, Any]] = {}
    for i, e in enumerate(entries):
        try:
            p = IndexPackage.model_validate(e)
        except ValidationError as err:
            warnings.append(f"package #{i + 1} skipped: {err.errors()[0].get('msg', 'invalid')}")
            continue
        if p.name in out:
            warnings.append(f"package {p.name} is listed twice; the first entry is used")
            continue
        if p.licence and licence_problem(p.licence):
            warnings.append(f"package {p.name} skipped: its licence is not accepted")
            continue
        versions = []
        for v in p.versions:
            url = urljoin(base_url, v.url)
            if check_index_url(url):
                warnings.append(f"{p.name} {v.version} skipped: its package URL is not https")
                continue
            versions.append({**v.model_dump(), "url": url})
        if not versions:
            continue
        versions.sort(key=_version_key, reverse=True)
        stable = [v for v in versions if "-" not in v["version"]]
        out[p.name] = {
            **p.model_dump(exclude={"versions"}),
            "latest": (stable or versions)[0]["version"],
            "versions": versions,
        }
    name = str(raw.get("name") or "")[:200]
    return name, sorted(out.values(), key=lambda x: x["name"]), warnings


def _version_key(v: dict[str, Any]) -> Any:
    from functools import cmp_to_key

    return cmp_to_key(compare_versions)(v["version"])


@dataclass
class Fetched:
    status: int  # 200, or 304 when the cached copy is still current
    body: bytes
    etag: str
    last_modified: str
    url: str


async def fetch(
    url: str,
    *,
    max_bytes: int,
    etag: str = "",
    last_modified: str = "",
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 20.0,
) -> Fetched:
    """GET an https URL through the SSRF-safe transport, following at most 3 https redirects."""
    current = url
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json, application/zip, */*"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
            trust_env=False,
            transport=transport or net._public_transport(),
            headers=headers,
        ) as c:
            for _ in range(4):
                if err := check_index_url(current):
                    raise FetchError(err)
                await _resolve(urlparse(current).hostname or "")  # early refusal; enforced again at connect
                async with c.stream("GET", current) as r:
                    if r.is_redirect and r.headers.get("location"):
                        current = urljoin(current, r.headers["location"])
                        continue
                    if r.status_code == 304:
                        return Fetched(304, b"", etag, last_modified, current)
                    if r.status_code != 200:
                        raise FetchError(f"{current} answered HTTP {r.status_code}.")
                    declared = r.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > max_bytes:
                        raise FetchError(f"{current} is larger than {max_bytes // 1024**2} MiB.")
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) > max_bytes:
                            raise FetchError(f"{current} is larger than {max_bytes // 1024**2} MiB.")
                    return Fetched(
                        200,
                        bytes(body),
                        r.headers.get("etag", "")[:300],
                        r.headers.get("last-modified", "")[:100],
                        current,
                    )
            raise FetchError("Too many redirects.")
    except FetchError:
        raise
    except ValueError as e:  # refused address
        raise FetchError(f"{urlparse(current).hostname}: {e}") from None
    except (httpx.HTTPError, httpcore.ConnectError, OSError) as e:
        raise FetchError(f"Could not fetch {current}: {_reason(e)}") from None


async def fetch_package(
    url: str, sha256: str, *, max_bytes: int, transport: httpx.AsyncBaseTransport | None = None
) -> bytes:
    """Download a package and check it against the sha256 the index lists."""
    got = await fetch(url, max_bytes=max_bytes, transport=transport, timeout=60.0)
    digest = hashlib.sha256(got.body).hexdigest()
    if digest != sha256:
        raise FetchError("The downloaded package does not match the sha256 listed in the index.")
    return got.body


def find_version(packages: list[dict[str, Any]], name: str, version: str | None) -> dict[str, Any] | None:
    for p in packages:
        if p.get("name") == name:
            want = version or p.get("latest")
            for v in p.get("versions", []):
                if v.get("version") == want:
                    return {"package": p, "version": v}
    return None
