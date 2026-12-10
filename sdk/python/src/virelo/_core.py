# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared plumbing for the sync and async clients: configuration, errors, retries and SSE parsing."""

from __future__ import annotations

import json
import os
import random
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from virelo._version import __version__

USER_AGENT = f"virelo-python/{__version__}"
DEFAULT_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
DIRECT_UPLOAD_MAX = 64 * 1024**2  # larger files use chunked uploads
IDEMPOTENT = frozenset({"GET", "HEAD", "PUT", "DELETE", "OPTIONS"})
RETRY_STATUSES = frozenset({429, 502, 503, 504})


# ---------------------------------------------------------------------------- errors


class VireloError(Exception):
    """Base class for every error raised by this package."""


class APIConnectionError(VireloError):
    """The server could not be reached (DNS, refused connection, TLS, timeout)."""


class APIError(VireloError):
    """The API answered with a non-2xx status. `message` is the server's `detail`."""

    def __init__(self, message: str, status: int, code: str | None = None, body: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.body = body

    def __str__(self) -> str:
        return f"{self.message} (HTTP {self.status}{', ' + self.code if self.code else ''})"


class AuthenticationError(APIError):
    """401: missing, revoked or invalid API key."""


class PermissionDeniedError(APIError):
    """403: your role in the workspace does not allow this (for example a viewer writing)."""


class NotFoundError(APIError):
    """404: it does not exist, or it is in a workspace you are not a member of."""


class ConflictError(APIError):
    """409: the resource is in a state that does not allow this right now."""


class ValidationError(APIError):
    """422 (or 400): the request was rejected as invalid."""


class RateLimitError(APIError):
    """429: a rate limit or a local quota was hit."""


class ServerError(APIError):
    """5xx: the server or one of its services had a problem."""


def _error_class(status: int) -> type[APIError]:
    if status == 401:
        return AuthenticationError
    if status == 403:
        return PermissionDeniedError
    if status == 404:
        return NotFoundError
    if status == 409:
        return ConflictError
    if status in (400, 413, 416, 422):
        return ValidationError
    if status == 429:
        return RateLimitError
    if status >= 500:
        return ServerError
    return APIError


def error_from_response(r: httpx.Response) -> APIError:
    try:
        body: Any = r.json()
    except ValueError:
        body = r.text
    detail = body.get("detail") if isinstance(body, dict) else None
    code = None
    if isinstance(detail, str) and detail:
        message = detail
    elif isinstance(detail, list):
        parts = []
        for d in detail:
            if isinstance(d, dict):
                loc = [str(x) for x in d.get("loc", []) if x not in ("body", "query", "path")]
                parts.append((f"{loc[-1]}: " if loc else "") + str(d.get("msg", "is invalid")))
        message, code = "; ".join(parts) or f"HTTP {r.status_code}", "validation_error"
    elif isinstance(detail, dict):
        code = detail.get("code") if isinstance(detail.get("code"), str) else None
        message = str(detail.get("message") or code or detail)
    else:
        message = f"HTTP {r.status_code}"
    return _error_class(r.status_code)(message, r.status_code, code, body)


# ---------------------------------------------------------------------------- configuration


def config_path() -> Path:
    if p := os.environ.get("VIRELO_CONFIG"):
        return Path(p).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "virelo" / "config.json"


def load_config() -> dict[str, Any]:
    try:
        data = json.loads(config_path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(values: dict[str, Any]) -> Path:
    """Write the CLI configuration (readable by the current user only: it holds the API key)."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(values, f, indent=2)
    os.replace(tmp, path)
    return path


def normalise_base_url(url: str) -> str:
    """Accept `https://host`, `https://host/` or `https://host/api` and return `https://host`."""
    url = url.strip().rstrip("/")
    if url.endswith("/api"):
        url = url[: -len("/api")]
    if not url.startswith(("http://", "https://")):
        raise VireloError(f"The base URL must start with https:// (got {url!r})")
    return url


@dataclass
class Settings:
    base_url: str
    api_key: str | None
    workspace_id: str | None = None


def resolve_settings(base_url: str | None, api_key: str | None, workspace_id: str | None = None) -> Settings:
    """Explicit arguments win, then VIRELO_* environment variables, then the CLI config file."""
    cfg = load_config()
    url = base_url or os.environ.get("VIRELO_BASE_URL") or cfg.get("base_url")
    if not url:
        raise VireloError("No Virelo URL: pass base_url=, set VIRELO_BASE_URL or run `virelo login`.")
    key = api_key or os.environ.get("VIRELO_API_KEY") or cfg.get("api_key")
    if not key and cfg.get("api_key_store") == "keychain":  # `virelo login` keeps it in the system keychain
        from virelo.credentials import account_key

        key = account_key(normalise_base_url(url))
    ws = workspace_id or os.environ.get("VIRELO_WORKSPACE") or cfg.get("workspace_id")
    return Settings(normalise_base_url(url), key, ws)


def default_headers(api_key: str | None) -> dict[str, str]:
    h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if api_key:
        h["Authorization"] = f"Bearer {api_key}"
    return h


# ---------------------------------------------------------------------------- retries


def should_retry(method: str, status: int | None, exc: BaseException | None) -> bool:
    if exc is not None:
        if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout):
            return True  # the request never reached the server
        return method in IDEMPOTENT and isinstance(exc, httpx.TransportError)
    if status == 429:
        return True  # refused before any work was done
    return status in RETRY_STATUSES and method in IDEMPOTENT


def backoff_seconds(attempt: int, retry_after: str | None = None, cap: float = 20.0) -> float:
    if retry_after:
        try:
            return min(max(float(retry_after), 0.0), cap)
        except ValueError:
            pass
    return min(cap, 0.5 * 2**attempt) * (0.5 + random.random() / 2)


# ---------------------------------------------------------------------------- Server-Sent Events


@dataclass
class SSEMessage:
    data: str
    id: str | None = None
    event: str | None = None


class SSEParser:
    """Incremental text/event-stream parser (comments and keep-alives are dropped)."""

    def __init__(self) -> None:
        self._data: list[str] = []
        self._id: str | None = None
        self._event: str | None = None

    def feed_line(self, line: str) -> SSEMessage | None:
        line = line.rstrip("\r")
        if line == "":
            if not self._data:
                self._id = self._event = None
                return None
            msg = SSEMessage("\n".join(self._data), self._id, self._event)
            self._data, self._id, self._event = [], None, None
            return msg
        if line.startswith(":"):
            return None
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "data":
            self._data.append(value)
        elif field == "id":
            self._id = value
        elif field == "event":
            self._event = value
        return None


def iter_sse(lines: Iterable[str]) -> Iterator[SSEMessage]:
    p = SSEParser()
    for line in lines:
        if (m := p.feed_line(line)) is not None:
            yield m


def path_id(value: Any) -> str:
    """Accept a model or an id string wherever an id is expected."""
    return str(getattr(value, "id", value))
