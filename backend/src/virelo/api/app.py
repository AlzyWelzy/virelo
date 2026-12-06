# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import logging
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from starlette.responses import Response

from virelo import __version__
from virelo.api import mcp_server
from virelo.api.routers import (
    admin,
    admin_external_ai,
    admin_gateway,
    admin_hub,
    admin_identity,
    admin_models,
    admin_ops,
    admin_social,
    agents,
    assets,
    auth,
    automations,
    chat,
    collab_comments,
    collab_data,
    collab_notifications,
    creative,
    evals,
    external_ai,
    hooks,
    hub,
    jobs,
    knowledge,
    media,
    passkeys,
    social,
    sso,
    system,
    voice,
    webhooks,
    workspaces,
    workspaceui,
)
from virelo.api.routers import coding as coding_router
from virelo.api.routers import coding_sessions as coding_sessions_router
from virelo.api.routers import coding_teams as coding_teams_router
from virelo.api.routers import ops as ops_router
from virelo.jobs import handlers as _job_handlers  # noqa: F401  (registers job kinds)

log = logging.getLogger("virelo.api")

REQUESTS = Counter("virelo_http_requests_total", "HTTP requests", ["method", "route", "status"])
LATENCY = Histogram("virelo_http_request_seconds", "HTTP request latency", ["method", "route"])


UNSTORABLE = (
    "The request contains a value that can't be stored: a NUL character, an invalid Unicode character, "
    "NaN or Infinity, or a number or date out of range. Remove it and try again."
)


def _unstorable_value(e: BaseException) -> bool:
    """A database DataError (or the driver refusing a value before sending it) anywhere in the cause chain."""
    import psycopg
    from sqlalchemy.exc import DataError

    seen = 0
    cur: BaseException | None = e
    while cur is not None and seen < 10:
        if isinstance(cur, DataError | psycopg.DataError):
            return True
        if isinstance(cur, UnicodeEncodeError) and "surrogates not allowed" in str(cur):
            return True
        cur, seen = cur.__cause__ or cur.__context__, seen + 1
    return False


GONE = (
    "Something this request refers to was deleted while it was running (for example the workspace or the "
    "account). Reload and try again."
)


def _sqlstate_in_chain(e: BaseException, state: str) -> bool:
    seen = 0
    cur: BaseException | None = e
    while cur is not None and seen < 10:
        if (
            getattr(cur, "sqlstate", None) == state
            or getattr(getattr(cur, "orig", None), "sqlstate", None) == state
        ):
            return True
        cur, seen = cur.__cause__ or cur.__context__, seen + 1
    return False


def _parent_deleted(e: BaseException) -> bool:
    """A foreign-key violation (SQLSTATE 23503) anywhere in the cause chain: a row was inserted that points at
    one deleted at the same moment (an account or workspace deleted while one of its requests was running)."""
    return _sqlstate_in_chain(e, "23503")


ACCESS_GONE = (
    "This change is not allowed (any more): your access to this workspace changed while the request was "
    "running, for example the account or the membership was removed. Reload and try again."
)


def _row_security_refused(e: BaseException) -> bool:
    """Row-level security refused a write (SQLSTATE 42501) after the API's own checks passed: the user's
    membership or account was removed while the request was running. A 403, not a 500."""
    return _sqlstate_in_chain(e, "42501")


def _loggable_path(path: str) -> str:
    """The request path for logs, without the secret token of an incoming automation webhook."""
    from virelo.ops.tracing import loggable_path

    return loggable_path(path)


def create_app() -> FastAPI:
    app = FastAPI(
        title="Virelo API",
        version=__version__,
        description="Free, open-source, self-hosted AI operating system. License: AGPL-3.0-or-later.",
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    for r in (
        system.router,
        auth.router,
        workspaces.router,
        chat.router,
        admin.router,
        admin_models.router,
        assets.router,
        jobs.router,
        knowledge.router,
        media.router,
        agents.router,
        webhooks.router,
        sso.router,
        passkeys.router,
        admin_identity.router,
        collab_comments.router,
        collab_notifications.router,
        collab_data.router,
        collab_data.admin_router,
        automations.router,
        hooks.router,
        ops_router.router,
        admin_ops.router,
        evals.router,
        coding_router.router,
        coding_sessions_router.router,
        coding_teams_router.router,
        hub.router,
        admin_hub.router,
        creative.router,
        workspaceui.router,
        social.router,
        admin_social.router,
        voice.router,
        external_ai.router,
        admin_external_ai.router,
        admin_gateway.router,
    ):
        app.include_router(r, prefix="/api")

    mcp_server.mount(app)  # /api/mcp (Streamable HTTP, API-key auth)

    from virelo.ops.tracing import instrument_api

    instrument_api(app)  # OpenTelemetry -> local Tempo, when VIRELO_OTEL_ENABLED

    @app.middleware("http")
    async def metrics_and_headers(request: Request, call_next):
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as e:
            path = _loggable_path(request.url.path)
            if _unstorable_value(e):
                # Input the database cannot store (a NUL character, NaN in JSON, a number or date out of range):
                # the client's mistake, so a clear 422 instead of a 500.
                log.warning("refused unstorable input on %s %s: %s", request.method, path, type(e).__name__)
                response = JSONResponse({"detail": UNSTORABLE}, status_code=422)
            elif _parent_deleted(e):
                log.warning("refused a write on %s %s: its parent row was deleted", request.method, path)
                response = JSONResponse({"detail": GONE}, status_code=409)
            elif _row_security_refused(e):
                # Logged as a warning: outside a race it would point at a missing check in the API.
                log.warning("row-level security refused a write on %s %s", request.method, path)
                response = JSONResponse({"detail": ACCESS_GONE}, status_code=403)
            else:
                log.exception("unhandled error on %s %s", request.method, path)
                response = JSONResponse({"detail": "Internal error"}, status_code=500)
        route = request.scope.get("route")
        path = getattr(route, "path", "unmatched")
        REQUESTS.labels(request.method, path, response.status_code).inc()
        LATENCY.labels(request.method, path).observe(time.perf_counter() - start)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if request.url.path.startswith("/api/") and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/metrics", include_in_schema=False)
    async def metrics(request: Request) -> Response:
        # Only reachable from inside the stack (Prometheus); refuse requests that came through the proxy.
        if request.headers.get("x-forwarded-for"):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/docs/api", include_in_schema=False)
    async def docs_redirect() -> RedirectResponse:
        return RedirectResponse("/api/docs")

    return app
