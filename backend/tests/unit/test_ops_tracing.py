# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pinned OpenTelemetry instrumentation produces spans for FastAPI routes (in memory, no exporter), and
health/metrics endpoints are excluded the way instrument_api configures them."""

from __future__ import annotations

import httpx
from fastapi import FastAPI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


async def test_fastapi_spans_and_exclusions():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app = FastAPI()

    @app.get("/api/things/{thing_id}")
    async def thing(thing_id: str) -> dict:
        return {"id": thing_id}

    @app.get("/api/health/ready")
    async def ready() -> dict:
        return {"ok": True}

    from virelo.ops import tracing

    tracing.instrument_app(app, tracer_provider=provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/api/things/42?code=SECRETCODE&state=x")).status_code == 200
        assert (await c.get("/api/health/ready")).status_code == 200
    names = {s.name for s in exporter.get_finished_spans()}
    assert any("/api/things/{thing_id}" in n for n in names)  # route template, not the raw id
    assert not any("health" in n for n in names)
    for sp in exporter.get_finished_spans():
        assert "SECRETCODE" not in str(dict(sp.attributes or {})), sp.attributes


async def test_no_trace_context_or_full_url_for_requests_leaving_the_server(monkeypatch):
    from opentelemetry import propagate
    from opentelemetry.instrumentation.httpx import AsyncOpenTelemetryTransport
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

    from virelo.ops import tracing

    monkeypatch.setattr(
        propagate, "_HTTP_TEXT_FORMAT", tracing.LocalOnlyPropagator(TraceContextTextMapPropagator())
    )
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    seen: dict[str, httpx.Headers] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen[req.url.host] = req.headers
        return httpx.Response(200)

    transport = AsyncOpenTelemetryTransport(
        httpx.MockTransport(handler), tracer_provider=provider, request_hook=tracing._mark_request_async
    )
    async with httpx.AsyncClient(transport=transport) as c:
        await c.get("http://llm:8000/v1/models")
        await c.get("https://hooks.example.org/T0K3N/secret?key=abc")
        await c.get("http://embed:80/health")
    assert "traceparent" in seen["llm"] and "traceparent" in seen["embed"]
    assert "traceparent" not in seen["hooks.example.org"]
    urls = [
        str(s.attributes.get("url.full") or s.attributes.get("http.url"))
        for s in exporter.get_finished_spans()
    ]
    assert "https://hooks.example.org/…" in urls and not any("T0K3N" in u or "abc" in u for u in urls)
