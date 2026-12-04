# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hub sources: refreshing the cached copy of each index, and the optional default index."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import httpx
from sqlalchemy import func, select

from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models_hub import HubSource
from virelo.hub import index

log = logging.getLogger("virelo.hub")


def source_out(src: HubSource, *, admin: bool = False) -> dict[str, Any]:
    out = {
        "id": str(src.id),
        "url": src.url,
        "name": src.name or src.url,
        "enabled": src.enabled,
        "is_default": src.is_default,
        "status": src.status,
        "error": src.error,
        "package_count": len(src.packages or []),
        "fetched_at": src.fetched_at.isoformat() if src.fetched_at else None,
    }
    if admin:
        out["created_at"] = src.created_at.isoformat() if src.created_at else None
    return out


async def refresh(
    source_id: uuid.UUID, *, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    """Fetch one index and update its cache. A failure keeps the previous cache and records the error."""
    async with db_session(is_admin=True) as s:
        src = await s.get(HubSource, source_id)
        if src is None:
            return {"status": "missing"}
        url, etag, modified = src.url, src.etag, src.last_modified
        have_cache = bool(src.packages)
    try:
        got = await index.fetch(
            url,
            max_bytes=get_settings().hub_max_index_bytes,
            etag=etag if have_cache else "",
            last_modified=modified if have_cache else "",
            transport=transport,
        )
        if got.status == 304:
            result: dict[str, Any] = {"status": "ok", "not_modified": True}
            name, packages, warnings = None, None, []
        else:
            try:
                raw = json.loads(got.body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
                raise index.FetchError("The index is not valid JSON.") from None
            name, packages, warnings = index.normalise_index(raw, got.url)
            result = {"status": "ok", "packages": len(packages), "warnings": warnings[:20]}
        error = "; ".join(warnings[:5])
        status = "ok"
    except index.FetchError as e:
        result, status, error = {"status": "error", "error": str(e)}, "error", str(e)
        got, name, packages = None, None, None
    async with db_session(is_admin=True) as s:
        src = await s.get(HubSource, source_id)
        if src is None:
            return {"status": "missing"}
        src.status, src.error = status, error[:2000]
        if packages is not None:
            src.packages = packages
            if name and not src.name:
                src.name = name[:200]
        if got is not None:
            src.etag, src.last_modified = got.etag, got.last_modified
            src.fetched_at = func.now()
    return result


async def enabled_source_ids() -> list[str]:
    async with db_session(is_admin=True) as s:
        return [str(i) for i in await s.scalars(select(HubSource.id).where(HubSource.enabled.is_(True)))]


async def ensure_default_source() -> None:
    """Add VIRELO_HUB_DEFAULT_INDEX_URL as a source once (an administrator may remove it afterwards)."""
    from virelo.services.settings_store import get_setting, put_setting

    url = get_settings().hub_default_index_url.strip()
    if not url or index.check_index_url(url):
        return
    async with db_session(is_admin=True) as s:
        seen, _ = await get_setting(s, "hub.default_index")
        if seen.get("url") == url:
            return
        if not await s.scalar(select(HubSource.id).where(HubSource.url == url)):
            s.add(HubSource(url=url, name="", enabled=True, is_default=True, status="pending"))
        await put_setting(s, "hub.default_index", {"url": url}, None, actor=None)
