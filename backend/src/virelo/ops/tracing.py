# SPDX-License-Identifier: AGPL-3.0-or-later
"""OpenTelemetry tracing for the API and the worker, exported over OTLP/HTTP to the local Grafana Tempo only.

Off unless VIRELO_OTEL_ENABLED=true (compose turns it on). VIRELO_OTEL_SAMPLE_RATIO sets the head sampling
ratio (parent-based, so a trace is kept or dropped as a whole). The exporter refuses any endpoint that is not
an internal service name or a private/loopback address: traces never leave the server. Instrumented: FastAPI,
httpx, SQLAlchemy, and Temporal (client, workflows, activities) through the SDK's tracing interceptor.

Outbound requests to the internet (web research, webhooks) are traced too, but they never carry trace
context headers (`traceparent`) to the remote site, and their recorded URL is cut to scheme and host, because
webhook URLs and fetched pages can hold tokens in their path or query.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlparse

from virelo.ops.settings import ops_settings

log = logging.getLogger("virelo.tracing")
_state = {"configured": False, "enabled": False}
# Set by the httpx request hook just before the instrumentation injects trace headers into that request.
_external_request: ContextVar[bool] = ContextVar("virelo_otel_external_request", default=False)


def endpoint_is_local(url: str) -> bool:
    """True for compose service names (no dot), localhost and private/loopback IP literals."""
    try:
        p = urlparse(url)
    except ValueError:
        return False
    host = (p.hostname or "").strip()
    if p.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host  # a single-label name resolves only inside the compose network
    return ip.is_private or ip.is_loopback


def _mark_request(span: Any, request: Any) -> None:
    """httpx request hook: remember whether this request leaves the server, and redact its URL if so."""
    url = request.url
    external = not endpoint_is_local(str(url))
    _external_request.set(external)
    if external and span is not None and span.is_recording():
        short = f"{url.scheme}://{url.host}/…"
        span.set_attribute("url.full", short)
        span.set_attribute("http.url", short)


async def _mark_request_async(span: Any, request: Any) -> None:
    _mark_request(span, request)


class LocalOnlyPropagator:
    """Wraps the global propagator: injects trace context only into requests to local services."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def extract(self, carrier: Any, context: Any = None, getter: Any = None) -> Any:
        kw = {"getter": getter} if getter is not None else {}
        return self.inner.extract(carrier, context=context, **kw)

    def inject(self, carrier: Any, context: Any = None, setter: Any = None) -> None:
        if _external_request.get():
            _external_request.set(False)
            return
        kw = {"setter": setter} if setter is not None else {}
        self.inner.inject(carrier, context=context, **kw)

    @property
    def fields(self) -> set[str]:
        return self.inner.fields


def setup_tracing(service_name: str) -> bool:
    """Install the global tracer provider once per process. Returns whether tracing is on."""
    if _state["configured"]:
        return _state["enabled"]
    _state["configured"] = True
    s = ops_settings()
    if not s.otel_enabled:
        return False
    if not endpoint_is_local(s.otel_endpoint):
        log.warning(
            "tracing disabled: %s is not a local endpoint (traces never leave the server)", s.otel_endpoint
        )
        return False
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

    from virelo import __version__

    ratio = min(1.0, max(0.0, s.otel_sample_ratio))
    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name, "service.version": __version__}),
        sampler=ParentBased(TraceIdRatioBased(ratio)),
    )
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=s.otel_endpoint.rstrip("/") + "/v1/traces", timeout=5))
    )
    trace.set_tracer_provider(provider)

    from opentelemetry import propagate
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    propagate.set_global_textmap(LocalOnlyPropagator(propagate.get_global_textmap()))  # type: ignore[arg-type]
    HTTPXClientInstrumentor().instrument(request_hook=_mark_request, async_request_hook=_mark_request_async)
    _instrument_sqlalchemy()
    _state["enabled"] = True
    log.info("tracing on: %s -> %s (sample ratio %.2f)", service_name, s.otel_endpoint, ratio)
    return True


def _instrument_sqlalchemy() -> None:
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    from virelo.db import engine

    # The instrumentation declares support up to SQLAlchemy 2.0; its engine event hooks work on 2.1 too.
    SQLAlchemyInstrumentor().instrument(
        engine=engine().sync_engine, enable_commenter=False, skip_dep_check=True
    )


_HOOK_PATH = re.compile(r"^/+api/+hooks(?:/|$)")
_HOOK_TOKEN = re.compile(r"whk_[^/?#]*")  # a token in any other path (one that matched no route, say)


def loggable_path(path: str) -> str:
    """A request path safe for logs and traces: the secret token of an incoming automation webhook
    (POST /api/hooks/<token>) is replaced, whatever follows it."""
    if _HOOK_PATH.match(path or ""):
        return "/api/hooks/[token]"
    return _HOOK_TOKEN.sub("[token]", path) if "whk_" in path else path


def _strip_query(span: Any, scope: dict[str, Any]) -> None:
    """Server spans keep the path but never the query string (sign-in callbacks carry codes and tokens),
    and never an incoming-webhook token (it is the whole credential of that webhook)."""
    if span is None or not span.is_recording():
        return
    raw = scope.get("path", "")
    path = loggable_path(raw)
    if not scope.get("query_string") and path == raw:
        return
    span.set_attribute("http.target", path)
    if path != raw:
        span.set_attribute("url.path", path)
    if scope.get("query_string"):
        span.set_attribute("url.query", "[redacted]")
    if scope.get("server"):
        host, port = scope["server"]
        span.set_attribute("http.url", f"{scope.get('scheme', 'http')}://{host}:{port}{path}")
    else:
        span.set_attribute("http.url", path)


def instrument_app(app: Any, **kw: Any) -> None:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    # Health checks and metrics scrapes would drown real traffic.
    FastAPIInstrumentor.instrument_app(
        app,
        excluded_urls="api/health/.*,api/metrics,api/internal/.*",
        server_request_hook=_strip_query,
        **kw,
    )


def instrument_api(app: Any) -> None:
    if setup_tracing("virelo-api"):
        instrument_app(app)


def temporal_interceptors() -> list[Any]:
    """Temporal client interceptors: trace propagation API -> workflow -> activities, when tracing is on."""
    if not _state["enabled"]:
        return []
    from temporalio.contrib.opentelemetry import TracingInterceptor

    return [TracingInterceptor()]
