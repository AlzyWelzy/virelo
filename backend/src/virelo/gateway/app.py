# SPDX-License-Identifier: AGPL-3.0-or-later
"""virelo-gateway: one authenticated entry point to the models this server runs (docs/MODEL_GATEWAY.md).

  GET  /v1/models, /v1/models/{id}            model aliases this key may use, with capabilities
  POST /v1/chat/completions                  OpenAI Chat Completions
  POST /v1/completions                       OpenAI (legacy) Completions
  POST /v1/responses                         OpenAI Responses (Codex); GET /v1/responses/{id}, POST .../cancel
  POST /anthropic/v1/messages                Anthropic Messages (Claude Code); .../messages/count_tokens
  GET  /anthropic/v1/models                  the same aliases, in Anthropic's list format
  POST /v1/embeddings, /v1/rerank            embeddings and reranking
  POST /v1/ide/completions                   inline autocomplete (fill-in-the-middle), see fim.py

The protocols themselves are implemented by the model servers (vLLM serves all three natively); the gateway
adds authentication, per-key permissions and limits, stable model aliases, priority admission, cancellation,
metering and the request log. It never stores prompts or outputs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from virelo import __version__
from virelo.api.deps import client_ip
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models_gateway import GatewayRequest
from virelo.gateway import aliases as A
from virelo.gateway import fim
from virelo.gateway import responses_compat as RC
from virelo.gateway.keys import AuthError, KeyContext, authenticate
from virelo.gateway.metering import Meter, SSESplitter, observe_json, process_event, rename_model
from virelo.gateway.scheduler import Busy, PriorityLimiter

log = logging.getLogger("virelo.gateway")

REQUESTS = Counter("virelo_gateway_requests_total", "Gateway requests", ["protocol", "alias", "status"])
TTFT = Histogram(
    "virelo_gateway_ttft_seconds",
    "Time to first output token",
    ["protocol", "alias"],
    buckets=(0.05, 0.1, 0.2, 0.35, 0.5, 0.75, 1, 1.5, 2, 3, 5, 8, 13, 20, 30, 60),
)
DURATION = Histogram(
    "virelo_gateway_duration_seconds",
    "Request duration",
    ["protocol", "alias"],
    buckets=(0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60, 120, 300, 600),
)
QUEUE = Histogram(
    "virelo_gateway_queue_seconds",
    "Time waiting for a slot",
    ["upstream", "priority"],
    buckets=(0.001, 0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60),
)
TOKENS = Counter("virelo_gateway_tokens_total", "Tokens", ["alias", "direction"])
ACTIVE = Gauge("virelo_gateway_active", "Requests holding a slot", ["upstream"])
WAITING = Gauge("virelo_gateway_waiting", "Requests waiting for a slot", ["upstream"])

PRIORITY = {
    "fim": 0,
    "openai_chat": 1,
    "openai_responses": 1,
    "anthropic": 1,
    "openai_completions": 1,
    "rerank": 1,
    "embeddings": 1,
}

_limiters: dict[str, PriorityLimiter] = {}
_http: httpx.AsyncClient | None = None


def limiter(upstream: str) -> PriorityLimiter:
    if upstream not in _limiters:
        s = get_settings()
        slots = {
            "llm": s.gateway_slots_llm,
            "coder": s.gateway_slots_coder,
            "embed": s.gateway_slots_embed,
            "rerank": s.gateway_slots_rerank,
        }[upstream]
        _limiters[upstream] = PriorityLimiter(slots, s.gateway_slots_per_user)
    return _limiters[upstream]


def http() -> httpx.AsyncClient:
    global _http
    if _http is None:
        _http = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10, read=600, write=60, pool=30),
            limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
        )
    return _http


# ---------------------------------------------------------------------------- errors in each protocol's shape

ANTHROPIC_TYPES = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    413: "request_too_large",
    429: "rate_limit_error",
    503: "overloaded_error",
    529: "overloaded_error",
}
OPENAI_TYPES = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    413: "invalid_request_error",
    429: "rate_limit_exceeded",
    503: "server_overloaded",
}


class GatewayError(Exception):
    def __init__(self, status: int, message: str, code: str = "", headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status, self.message, self.code, self.headers = status, message, code, headers or {}


def error_response(protocol: str, e: GatewayError, trace: str) -> JSONResponse:
    headers = {"x-request-id": trace, **e.headers}
    if protocol == "anthropic":
        body: dict[str, Any] = {
            "type": "error",
            "error": {"type": ANTHROPIC_TYPES.get(e.status, "api_error"), "message": e.message},
        }
    else:
        body = {
            "error": {
                "message": e.message,
                "type": OPENAI_TYPES.get(e.status, "server_error"),
                "param": None,
                "code": e.code or None,
            }
        }
    return JSONResponse(body, status_code=e.status, headers=headers)


# ---------------------------------------------------------------------------- request log and limits


async def _valkey():
    from virelo.api.deps import valkey

    return valkey()


async def check_limits(key: KeyContext) -> None:
    r = await _valkey()
    if key.requests_per_minute:
        bucket = f"gw:rpm:{key.key_id}:{int(time.time() // 60)}"
        n = await r.incr(bucket)
        if n == 1:
            await r.expire(bucket, 70)
        if n > key.requests_per_minute:
            raise GatewayError(
                429,
                f"This key allows {key.requests_per_minute} requests per minute.",
                "rate_limited",
                {"retry-after": str(60 - int(time.time()) % 60)},
            )
    day = datetime.now(UTC).strftime("%Y%m%d")
    if key.tokens_per_day:
        used = int(await r.get(f"gw:tpd:{key.key_id}:{day}") or 0)
        if used >= key.tokens_per_day:
            raise GatewayError(
                429,
                f"This key's daily allowance of {key.tokens_per_day} tokens is used up.",
                "tokens_exhausted",
                {"retry-after": "3600"},
            )
    daily = key.quotas.get("daily_tokens")
    if daily is None:
        from virelo.services.quotas import installation_defaults

        async with db_session(is_admin=True) as s:
            daily = (await installation_defaults(s)).get("daily_tokens")
    if daily:
        from virelo.services.quotas import tokens_used_24h

        if await tokens_used_24h(key.user_id) >= int(daily):
            raise GatewayError(
                429,
                "Your daily token allowance on this server is used up.",
                "quota_exceeded",
                {"retry-after": "3600"},
            )


async def record(
    key: KeyContext | None,
    m: Meter,
    *,
    protocol: str,
    status: int,
    priority: int,
    stream: bool,
    error: str,
    queue_s: float | None,
    client: str,
    trace: str,
    session: str,
) -> None:
    duration = time.monotonic() - m.start
    REQUESTS.labels(protocol, m.alias or "-", str(status)).inc()
    DURATION.labels(protocol, m.alias or "-").observe(duration)
    if m.ttft_ms is not None:
        TTFT.labels(protocol, m.alias or "-").observe(m.ttft_ms / 1000)
    if m.prompt_tokens:
        TOKENS.labels(m.alias, "in").inc(m.prompt_tokens)
    if m.completion_tokens:
        TOKENS.labels(m.alias, "out").inc(m.completion_tokens)
    if key is None:
        return
    try:
        if m.total_tokens and key.tokens_per_day:
            r = await _valkey()
            k = f"gw:tpd:{key.key_id}:{datetime.now(UTC).strftime('%Y%m%d')}"
            await r.incrby(k, m.total_tokens)
            await r.expire(k, 2 * 86400)
        if m.response_ids:
            r = await _valkey()
            for rid in m.response_ids:
                await r.set(f"gw:resp:{rid}", str(key.user_id), ex=7 * 86400)
        async with db_session(is_admin=True) as s:
            s.add(
                GatewayRequest(
                    user_id=key.user_id,
                    key_id=key.key_id,
                    protocol=protocol,
                    alias=m.alias[:64],
                    served_model=m.served[:200],
                    priority=priority,
                    stream=stream,
                    status_code=status,
                    error=error[:500],
                    queue_ms=None if queue_s is None else int(queue_s * 1000),
                    ttft_ms=m.ttft_ms,
                    duration_ms=int(duration * 1000),
                    prompt_tokens=m.prompt_tokens,
                    completion_tokens=m.completion_tokens,
                    tool_calls=m.tool_calls or None,
                    client=client[:120],
                    trace_id=trace[:64],
                    session_id=session[:80],
                )
            )
    except Exception:
        log.exception("recording a gateway request failed")


# ---------------------------------------------------------------------------- the proxy


def _client(request: Request) -> str:
    return (request.headers.get("user-agent") or "")[:120]


def _priority(request: Request, protocol: str, key: KeyContext) -> int:
    p = PRIORITY.get(protocol, 1)
    try:  # a client may lower its own priority (higher number), never raise it
        asked = int(request.headers.get("x-virelo-priority", p))
    except ValueError:
        asked = p
    return min(3, max(p, asked))


async def _body(request: Request) -> dict[str, Any]:
    limit = get_settings().gateway_max_body_mb * 1024 * 1024
    if int(request.headers.get("content-length") or 0) > limit:
        raise GatewayError(413, f"The request is larger than {get_settings().gateway_max_body_mb} MB.")
    raw = await request.body()
    if len(raw) > limit:
        raise GatewayError(413, f"The request is larger than {get_settings().gateway_max_body_mb} MB.")
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        raise GatewayError(400, "The request body is not valid JSON.") from None
    if not isinstance(body, dict):
        raise GatewayError(400, "The request body must be a JSON object.")
    return body


async def _alias_for(key: KeyContext, name: Any, upstreams: tuple[str, ...]) -> A.Alias:
    if not isinstance(name, str) or not name:
        raise GatewayError(400, "Name a model ('model'). GET /v1/models lists the ones available to you.")
    alias = await A.resolve(name)
    if alias is None or not key.may_use_model(name):
        raise GatewayError(
            404,
            f"The model '{name}' does not exist or this key may not use it. "
            "GET /v1/models lists the ones available to you.",
            "model_not_found",
        )
    if alias.upstream not in upstreams:
        raise GatewayError(400, f"'{name}' cannot be used with this endpoint.", "model_not_supported")
    if not alias.available:
        raise GatewayError(
            503,
            f"'{name}' is not available right now (its model server is starting or stopped).",
            "model_unavailable",
            {"retry-after": "30"},
        )
    return alias


def _apply_defaults(protocol: str, alias: A.Alias, body: dict[str, Any]) -> None:
    effort = alias.defaults.get("reasoning_effort")
    if effort:
        if protocol == "openai_chat":
            body.setdefault("reasoning_effort", effort)
        elif protocol == "openai_responses":
            r = body.get("reasoning")
            if r is None:
                body["reasoning"] = {"effort": effort}
            elif isinstance(r, dict) and not r.get("effort"):  # e.g. Codex: {"summary": "auto"}
                body["reasoning"] = {**r, "effort": effort}
    for k, v in alias.defaults.items():
        if k != "reasoning_effort":
            body.setdefault(k, v)


def _upstream_headers(upstream: str) -> dict[str, str]:
    h = {"content-type": "application/json"}
    if upstream in ("llm", "coder"):
        h["authorization"] = f"Bearer {get_settings().llm_api_key}"
    return h


async def proxy(
    request: Request,
    protocol: str,
    path: str,
    upstreams: tuple[str, ...] = ("llm", "coder"),
    transform=None,
    post=None,
    default_model: str | None = None,
    allow_stream: bool = True,
    rewrite_event=None,
) -> Response:
    """Authenticate, check limits, admit by priority and forward one request to the model server.

    transform(body, alias_defaults) -> (upstream_body, upstream_path) rewrites a request for the upstream
    (raising ValueError for a bad request); post(data, request_body, trace, alias) -> dict rewrites a
    non-streamed reply and rewrite_event(obj) each streamed JSON event in place. default_model is used when
    the body names none."""
    trace = request.headers.get("x-request-id") or uuid.uuid4().hex
    session = (
        request.headers.get("x-virelo-session-id") or request.headers.get("x-claude-code-session-id") or ""
    )
    key: KeyContext | None = None
    m = Meter(protocol=protocol, alias="", served="")
    priority = PRIORITY.get(protocol, 1)
    stream = False
    try:
        try:
            key = await authenticate(request.headers, client_ip(request))
        except AuthError as e:
            raise GatewayError(e.status, e.message, "invalid_api_key", e.headers) from None
        if not key.may_use_protocol(protocol):
            raise GatewayError(403, f"This key may not use the {protocol} endpoint.", "protocol_not_allowed")
        body = await _body(request)
        if default_model and not body.get("model"):
            body["model"] = default_model
        alias = await _alias_for(key, body.get("model"), upstreams)
        m.alias, m.served = alias.alias, alias.served_model
        await check_limits(key)
        request_body = dict(body)
        priority = _priority(request, protocol, key)
        body["model"] = alias.served_model
        _apply_defaults(protocol, alias, body)
        stream = bool(body.get("stream")) and allow_stream
        keep_usage = True
        if stream and protocol in ("openai_chat", "openai_completions"):
            so = body.get("stream_options") or {}
            keep_usage = bool(so.get("include_usage"))
            body["stream_options"] = {**so, "include_usage": True}
        upstream_path = path
        if transform:
            try:
                body, upstream_path = transform(body, {**alias.defaults, "_served_root": alias.served_root})
            except ValueError as e:
                raise GatewayError(400, str(e), "invalid_request") from None
        lim = limiter(alias.upstream)
        t0 = time.monotonic()
        try:
            await lim.acquire(str(key.user_id), priority)
        except Busy as b:
            raise GatewayError(
                503,
                "The model server is busy; try again shortly.",
                "busy",
                {"retry-after": str(b.retry_after)},
            ) from None
        queue_s = time.monotonic() - t0
        QUEUE.labels(alias.upstream, str(priority)).observe(queue_s)
        ACTIVE.labels(alias.upstream).set(lim.active)
        url = A.upstream_url(alias.upstream) + upstream_path
        headers = _upstream_headers(alias.upstream)
        if not stream:
            try:
                resp = await _cancellable(
                    request,
                    http().post(url, json=body, headers=headers, timeout=httpx.Timeout(900, connect=10)),
                )
            finally:
                lim.release(str(key.user_id))
                ACTIVE.labels(alias.upstream).set(lim.active)
            return await _finish_json(
                resp,
                m,
                key,
                protocol,
                priority,
                queue_s,
                request,
                trace,
                session,
                post=post,
                request_body=request_body,
            )
        return await _stream(
            request,
            url,
            body,
            headers,
            m,
            key,
            protocol,
            priority,
            queue_s,
            lim,
            keep_usage,
            trace,
            session,
            alias.upstream,
            rewrite_event,
        )
    except GatewayError as e:
        asyncio.create_task(
            record(
                key,
                m,
                protocol=protocol,
                status=e.status,
                priority=priority,
                stream=stream,
                error=e.message,
                queue_s=None,
                client=_client(request),
                trace=trace,
                session=session,
            )
        )
        return error_response(protocol, e, trace)


async def _cancellable(request: Request, coro):
    """Await `coro` unless the client disconnects first (then the upstream request is cancelled too)."""
    task = asyncio.ensure_future(coro)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=1.0)
            if done:
                return task.result()
            if await request.is_disconnected():
                task.cancel()
                raise GatewayError(499, "The client closed the request.", "client_closed")
    except httpx.HTTPError as e:
        raise GatewayError(
            502, f"The model server did not answer: {type(e).__name__}.", "upstream_error"
        ) from None


async def _finish_json(
    resp: httpx.Response,
    m: Meter,
    key: KeyContext,
    protocol: str,
    priority: int,
    queue_s: float,
    request: Request,
    trace: str,
    session: str,
    post=None,
    request_body: dict[str, Any] | None = None,
) -> Response:
    try:
        data = resp.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        if resp.status_code < 400:
            observe_json(m, data)
        rename_model(data, m.served, m.alias)
        if post is not None and resp.status_code < 400:
            data = post(data, request_body or {}, trace, m.alias)
    err = "" if resp.status_code < 400 else _upstream_error_text(data, resp)
    asyncio.create_task(
        record(
            key,
            m,
            protocol=protocol,
            status=resp.status_code,
            priority=priority,
            stream=False,
            error=err,
            queue_s=queue_s,
            client=_client(request),
            trace=trace,
            session=session,
        )
    )
    if data is None:
        return Response(
            resp.content,
            status_code=resp.status_code,
            headers={"x-request-id": trace},
            media_type=resp.headers.get("content-type"),
        )
    return JSONResponse(data, status_code=resp.status_code, headers={"x-request-id": trace})


def _upstream_error_text(data: Any, resp: httpx.Response) -> str:
    if isinstance(data, dict):
        e = data.get("error")
        if isinstance(e, dict):
            return str(e.get("message") or e)[:500]
        if e:
            return str(e)[:500]
        if data.get("message"):
            return str(data["message"])[:500]
    return resp.text[:500]


async def _stream(
    request: Request,
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    m: Meter,
    key: KeyContext,
    protocol: str,
    priority: int,
    queue_s: float,
    lim: PriorityLimiter,
    keep_usage: bool,
    trace: str,
    session: str,
    upstream: str,
    rewrite_event=None,
) -> Response:
    client = http()
    user = str(key.user_id)
    try:
        req = client.build_request("POST", url, json=body, headers={**headers, "accept": "text/event-stream"})
        resp = await client.send(req, stream=True)
    except httpx.HTTPError as e:
        lim.release(user)
        raise GatewayError(
            502, f"The model server did not answer: {type(e).__name__}.", "upstream_error"
        ) from None
    if resp.status_code >= 400:  # an error before streaming starts: pass it on as JSON
        try:
            await resp.aread()
        finally:
            await resp.aclose()
            lim.release(user)
        return await _finish_json(resp, m, key, protocol, priority, queue_s, request, trace, session)

    status = {"code": resp.status_code, "error": ""}

    async def gen():
        split = SSESplitter()
        try:
            async for chunk in resp.aiter_raw():
                for raw in split.feed(chunk):
                    out = process_event(m, raw, keep_usage_chunk=keep_usage, rewrite=rewrite_event)
                    if out is not None:
                        yield out
            tail = split.rest()
            if tail.strip():
                out = process_event(m, tail, keep_usage_chunk=keep_usage, rewrite=rewrite_event)
                if out is not None:
                    yield out
        except asyncio.CancelledError:
            status["code"], status["error"] = 499, "client closed the stream"
            raise
        except httpx.HTTPError as e:
            status["code"], status["error"] = 502, f"upstream stream broke: {type(e).__name__}"
        finally:
            await resp.aclose()  # closing the upstream connection makes vLLM abort the generation
            lim.release(user)
            ACTIVE.labels(upstream).set(lim.active)
            asyncio.create_task(
                record(
                    key,
                    m,
                    protocol=protocol,
                    status=status["code"],
                    priority=priority,
                    stream=True,
                    error=status["error"],
                    queue_s=queue_s,
                    client=_client(request),
                    trace=trace,
                    session=session,
                )
            )

    return StreamingResponse(
        gen(),
        status_code=resp.status_code,
        media_type="text/event-stream",
        headers={"x-request-id": trace, "cache-control": "no-cache", "x-accel-buffering": "no"},
    )


# ---------------------------------------------------------------------------- app


def _model_card(a: A.Alias) -> dict[str, Any]:
    return {
        "id": a.alias,
        "object": "model",
        "created": 0,
        "owned_by": "virelo",
        "virelo": {
            "description": a.description,
            "kind": {"llm": "chat", "coder": "autocomplete", "embed": "embedding", "rerank": "rerank"}[
                a.upstream
            ],
            "available": a.available,
            "context_length": a.context_length,
            "protocols": _protocols(a),
            "capabilities": a.capabilities,
            "model": a.model,
        },
    }


def _protocols(a: A.Alias) -> list[str]:
    return {
        "llm": ["openai_chat", "openai_responses", "openai_completions", "anthropic"],
        "coder": ["fim", "openai_completions"],
        "embed": ["embeddings"],
        "rerank": ["rerank"],
    }[a.upstream]


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if _http is not None:
            await _http.aclose()

    app = FastAPI(
        title="Virelo model gateway",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True}

    @app.get("/metrics")
    async def metrics(request: Request) -> Response:
        # Only Prometheus inside the stack reaches this path (Traefik routes /v1 and /anthropic only).
        for name, lim in _limiters.items():
            WAITING.labels(name).set(lim.stats()["waiting"])
            ACTIVE.labels(name).set(lim.active)
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    async def _listed(request: Request, protocol: str) -> tuple[KeyContext, list[A.Alias]] | JSONResponse:
        try:
            key = await authenticate(request.headers, client_ip(request))
        except AuthError as e:
            return error_response(
                protocol, GatewayError(e.status, e.message, "invalid_api_key", e.headers), uuid.uuid4().hex
            )
        items = sorted(
            (a for a in (await A.all_aliases()).values() if key.may_use_model(a.alias)),
            key=lambda a: (a.sort, a.alias),
        )
        return key, items

    @app.get("/v1/models")
    async def models(request: Request, all: bool = False):
        got = await _listed(request, "openai_chat")
        if isinstance(got, JSONResponse):
            return got
        _, items = got
        return {"object": "list", "data": [_model_card(a) for a in items if all or a.available]}

    @app.get("/v1/models/{model_id}")
    async def model(model_id: str, request: Request):
        got = await _listed(request, "openai_chat")
        if isinstance(got, JSONResponse):
            return got
        for a in got[1]:
            if a.alias == model_id:
                return _model_card(a)
        return error_response(
            "openai_chat",
            GatewayError(404, f"The model '{model_id}' does not exist.", "model_not_found"),
            uuid.uuid4().hex,
        )

    @app.get("/anthropic/v1/models")
    async def anthropic_models(request: Request):
        got = await _listed(request, "anthropic")
        if isinstance(got, JSONResponse):
            return got
        data = [
            {"type": "model", "id": a.alias, "display_name": a.alias, "created_at": "2026-01-01T00:00:00Z"}
            for a in got[1]
            if a.available and a.upstream == "llm"
        ]
        return {
            "data": data,
            "has_more": False,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
        }

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        return await proxy(request, "openai_chat", "/chat/completions", ("llm",))

    @app.post("/v1/completions")
    async def completions(request: Request):
        return await proxy(request, "openai_completions", "/completions", ("llm", "coder"))

    @app.post("/v1/responses")
    async def responses(request: Request):
        ns = RC.Namespaces()

        def transform(body: dict[str, Any], _defaults: dict[str, Any]) -> tuple[dict[str, Any], str]:
            prepared = RC.prepare(body)
            ns.by_flat, ns.by_pair, ns.custom = prepared.by_flat, prepared.by_pair, prepared.custom
            return body, "/responses"

        return await proxy(
            request,
            "openai_responses",
            "/responses",
            ("llm",),
            transform=transform,
            post=lambda data, *_: RC.restore_response(data, ns),
            rewrite_event=lambda obj: RC.restore_event(obj, ns),
        )

    async def _owned_response(request: Request, response_id: str, method: str, suffix: str = ""):
        trace = uuid.uuid4().hex
        try:
            key = await authenticate(request.headers, client_ip(request))
        except AuthError as e:
            return error_response(
                "openai_responses", GatewayError(e.status, e.message, headers=e.headers), trace
            )
        owner = await (await _valkey()).get(f"gw:resp:{response_id}")
        if owner != str(key.user_id):
            return error_response(
                "openai_responses", GatewayError(404, "No such response.", "not_found"), trace
            )
        url = A.upstream_url("llm") + f"/responses/{response_id}{suffix}"
        try:
            r = await http().request(method, url, headers=_upstream_headers("llm"), timeout=30)
        except httpx.HTTPError as e:
            return error_response("openai_responses", GatewayError(502, type(e).__name__), trace)
        try:
            data = r.json()
        except ValueError:
            return Response(r.content, status_code=r.status_code)
        return JSONResponse(data, status_code=r.status_code)

    @app.get("/v1/responses/{response_id}")
    async def get_response(response_id: str, request: Request):
        return await _owned_response(request, response_id, "GET")

    @app.post("/v1/responses/{response_id}/cancel")
    async def cancel_response(response_id: str, request: Request):
        return await _owned_response(request, response_id, "POST", "/cancel")

    @app.post("/anthropic/v1/messages")
    async def messages(request: Request):
        return await proxy(request, "anthropic", "/messages", ("llm",))

    @app.post("/anthropic/v1/messages/count_tokens")
    async def count_tokens(request: Request):
        return await proxy(request, "anthropic", "/messages/count_tokens", ("llm",))

    @app.post("/v1/embeddings")
    async def embeddings(request: Request):
        return await proxy(request, "embeddings", "/v1/embeddings", ("embed",))

    def _rerank_to_tei(body: dict[str, Any]) -> tuple[dict[str, Any], str]:
        docs = body.get("documents")
        if not isinstance(body.get("query"), str) or not isinstance(docs, list) or not docs:
            raise GatewayError(400, "Send 'query' (text) and 'documents' (a non-empty list).")
        texts = [d.get("text", "") if isinstance(d, dict) else str(d) for d in docs]
        return {
            "query": body["query"],
            "texts": texts,
            "truncate": True,
            "return_text": False,
            "_top_n": body.get("top_n"),
            "_return_documents": bool(body.get("return_documents")),
            "_texts": texts,
        }, "/rerank"

    @app.post("/v1/rerank")
    async def rerank(request: Request):
        return await rerank_proxy(request, _rerank_to_tei)

    @app.post("/v1/ide/completions")
    async def ide_completions(request: Request):
        return await fim.handle(request)

    return app


async def rerank_proxy(request: Request, to_tei) -> Response:
    """Rerank in the common (Cohere/Jina-style) format, served by text-embeddings-inference's /rerank."""
    trace = uuid.uuid4().hex
    key = None
    m = Meter(protocol="rerank", alias="", served="")
    try:
        try:
            key = await authenticate(request.headers, client_ip(request))
        except AuthError as e:
            raise GatewayError(e.status, e.message, "invalid_api_key", e.headers) from None
        if not key.may_use_protocol("rerank"):
            raise GatewayError(403, "This key may not use the rerank endpoint.", "protocol_not_allowed")
        body = await _body(request)
        alias = await _alias_for(key, body.get("model"), ("rerank",))
        m.alias, m.served = alias.alias, alias.served_model
        await check_limits(key)
        tei, path = to_tei(body)
        top_n, ret_docs, texts = tei.pop("_top_n"), tei.pop("_return_documents"), tei.pop("_texts")
        lim = limiter("rerank")
        try:
            await lim.acquire(str(key.user_id), 1)
        except Busy as b:
            raise GatewayError(
                503, "The reranker is busy; try again shortly.", "busy", {"retry-after": str(b.retry_after)}
            ) from None
        try:
            r = await _cancellable(
                request, http().post(A.upstream_url("rerank") + path, json=tei, timeout=120)
            )
        finally:
            lim.release(str(key.user_id))
        if r.status_code >= 400:
            try:
                detail = r.json()
            except ValueError:
                detail = None
            raise GatewayError(r.status_code if r.status_code < 500 else 502, _upstream_error_text(detail, r))
        ranked = sorted(r.json(), key=lambda x: -x["score"])
        if isinstance(top_n, int) and top_n > 0:
            ranked = ranked[:top_n]
        results = [
            {
                "index": x["index"],
                "relevance_score": x["score"],
                **({"document": {"text": texts[x["index"]]}} if ret_docs else {}),
            }
            for x in ranked
        ]
        asyncio.create_task(
            record(
                key,
                m,
                protocol="rerank",
                status=200,
                priority=1,
                stream=False,
                error="",
                queue_s=None,
                client=_client(request),
                trace=trace,
                session="",
            )
        )
        return JSONResponse(
            {"id": trace, "model": alias.alias, "results": results}, headers={"x-request-id": trace}
        )
    except GatewayError as e:
        asyncio.create_task(
            record(
                key,
                m,
                protocol="rerank",
                status=e.status,
                priority=1,
                stream=False,
                error=e.message,
                queue_s=None,
                client=_client(request),
                trace=trace,
                session="",
            )
        )
        return error_response("rerank", e, trace)


def main() -> None:
    import uvicorn

    logging.basicConfig(
        level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    uvicorn.run(
        "virelo.gateway.app:create_app",
        factory=True,
        host="0.0.0.0",
        port=8100,
        workers=1,
        proxy_headers=True,
        forwarded_allow_ips="*",
        access_log=False,
        timeout_graceful_shutdown=30,
    )
