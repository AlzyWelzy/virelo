# SPDX-License-Identifier: AGPL-3.0-or-later
"""Health endpoints and the Traefik forward-auth gate for /admin and /ops."""

from __future__ import annotations

import asyncio
from urllib.parse import quote

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text

from virelo.api.deps import load_principal, valkey
from virelo.config import get_settings
from virelo.db import db_session
from virelo.services import storage
from virelo.temporal_client import get_client

router = APIRouter(tags=["system"])


@router.get("/health/live")
async def live() -> dict:
    return {"status": "ok"}


@router.get("/health/ready")
async def ready() -> JSONResponse:
    checks: dict[str, str] = {}

    async def db() -> None:
        async with db_session() as s:
            await s.execute(text("select 1"))

    async def cache() -> None:
        await valkey().ping()

    async def temporal() -> None:
        await get_client()

    async def object_storage() -> None:
        await storage.ping()

    probes = (("database", db), ("cache", cache), ("temporal", temporal), ("storage", object_storage))
    for name, fn in probes:
        try:
            await asyncio.wait_for(fn(), 5)
            checks[name] = "ok"
        except Exception as e:
            checks[name] = f"error: {type(e).__name__}"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse(
        {"status": "ready" if ok else "not_ready", "checks": checks}, status_code=200 if ok else 503
    )


@router.get("/internal/forward-auth/superadmin")
async def forward_auth_superadmin(request: Request) -> Response:
    """Called by Traefik for every /admin and /ops request; the original request's cookies are forwarded."""
    p = await load_principal(request)
    ok = bool(p and p.session and p.user.is_superadmin and p.mfa_enrolled and p.mfa_ok)
    if ok:
        return Response(status_code=200, headers={"X-Virelo-User-Email": p.user.email})
    uri = request.headers.get("x-forwarded-uri", "/admin")
    if not uri.startswith("/") or uri.startswith("//"):
        uri = "/admin"
    if "text/html" in request.headers.get("accept", ""):
        # Absolute URL on the public origin: Traefik hands this Location to the browser as-is, and a
        # relative one gets resolved against the internal forward-auth address.
        base = get_settings().public_url.rstrip("/")
        if p and p.user.is_superadmin and not p.mfa_enrolled:
            return Response(
                status_code=302, headers={"Location": f"{base}/settings/security?next={quote(uri)}&admin=1"}
            )
        return Response(status_code=302, headers={"Location": f"{base}/login?next={quote(uri)}"})
    return JSONResponse({"detail": "Administrator sign-in required"}, status_code=401)
