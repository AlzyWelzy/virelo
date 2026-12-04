# SPDX-License-Identifier: AGPL-3.0-or-later
"""GitHub integration: a user's fine-grained personal access token, and the few REST calls Virelo makes.

Optional and off by default (VIRELO_GITHUB_ENABLED). The token is stored only encrypted (AES-GCM, purpose bound
to the user), is decrypted just before use, is never logged and is never returned by the API. Calls go through
the SSRF-safe transport used for every other outbound request.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from virelo.agents.tools import _public_transport
from virelo.config import get_settings
from virelo.db.models_coding import GitCredential
from virelo.security import crypto

PROVIDER = "github"
REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_]{20,255}$")
GITHUB_URL_RE = re.compile(r"^https://github\.com/([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")


class GitHubError(Exception):
    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def enabled() -> bool:
    return get_settings().github_enabled


def _purpose(user_id: uuid.UUID) -> str:
    return f"git-credential:{user_id}:{PROVIDER}"


def hint(token: str) -> str:
    return f"{token[:4]}…{token[-4:]}" if len(token) > 12 else "…"


def repo_from_url(url: str) -> str | None:
    m = GITHUB_URL_RE.match(url.strip())
    return m.group(1) if m else None


def clone_url(repo: str) -> str:
    return f"https://github.com/{repo}.git"


async def get_credential(s: AsyncSession, user_id: uuid.UUID) -> GitCredential | None:
    return await s.scalar(
        select(GitCredential).where(GitCredential.user_id == user_id, GitCredential.provider == PROVIDER)
    )


async def get_token(s: AsyncSession, user_id: uuid.UUID) -> tuple[str, str] | None:
    """(token, login) for the user, or None. Marks the credential as used."""
    cred = await get_credential(s, user_id)
    if not cred:
        return None
    token = crypto.decrypt_str(cred.token_enc, _purpose(user_id))
    cred.last_used_at = datetime.now(UTC)
    return token, cred.login


async def store_token(s: AsyncSession, user_id: uuid.UUID, token: str, login: str) -> GitCredential:
    cred = await get_credential(s, user_id)
    if cred is None:
        cred = GitCredential(user_id=user_id, provider=PROVIDER, token_enc=b"")
        s.add(cred)
    cred.token_enc = crypto.encrypt(token, _purpose(user_id))
    cred.token_hint = hint(token)
    cred.login = login[:200]
    await s.flush()
    return cred


async def request(
    token: str,
    method: str,
    path: str,
    *,
    json_body: Any = None,
    params: dict[str, Any] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Any:
    base = get_settings().github_api_url.rstrip("/")
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Virelo (self-hosted)",
    }
    try:
        async with httpx.AsyncClient(
            base_url=base,
            timeout=httpx.Timeout(20.0),
            follow_redirects=False,
            trust_env=False,
            transport=transport or _public_transport(),
            headers=headers,
        ) as c:
            r = await c.request(method, path, json=json_body, params=params)
    except (httpx.HTTPError, ValueError, OSError) as e:
        raise GitHubError(f"GitHub could not be reached ({type(e).__name__}).", 502) from e
    if r.status_code == 401:
        raise GitHubError("GitHub rejected the token. Connect GitHub again with a valid token.", 400)
    if r.status_code >= 400:
        try:
            body = r.json()
            msg = str(body.get("message") or "")
            errors = body.get("errors") or []
            extra = "; ".join(
                str(e.get("message") or e.get("code") or "") for e in errors if isinstance(e, dict)
            )
        except ValueError:
            msg, extra = "", ""
        text = f"GitHub: {msg or 'request failed'}" + (f" ({extra})" if extra else "")
        raise GitHubError(text[:500], 404 if r.status_code == 404 else 400 if r.status_code < 500 else 502)
    if r.status_code == 204 or not r.content:
        return None
    return r.json()


async def whoami(token: str, transport: httpx.AsyncBaseTransport | None = None) -> str:
    data = await request(token, "GET", "/user", transport=transport)
    return str((data or {}).get("login") or "")


def pr_out(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "number": p.get("number"),
        "title": p.get("title"),
        "state": p.get("state"),
        "draft": p.get("draft", False),
        "url": p.get("html_url"),
        "head": (p.get("head") or {}).get("ref"),
        "base": (p.get("base") or {}).get("ref"),
        "user": (p.get("user") or {}).get("login"),
        "created_at": p.get("created_at"),
        "updated_at": p.get("updated_at"),
    }
