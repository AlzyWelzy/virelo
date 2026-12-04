# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP API of the browser service.

POST /v1/browse  {url, wait_ms?, screenshot?, max_chars?}
    -> {final_url, status, title, text, truncated, links, screenshot_png_base64, blocked}
GET  /health

Errors are JSON {detail, blocked}: 400 bad URL, 403 private/internal target, 415 file download,
502 page could not be loaded, 503 busy (queue full), 504 deadline exceeded.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.engine import BrowseError, Engine

logging.basicConfig(
    level=os.environ.get("BROWSER_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s"
)


class BrowseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=4096)
    wait_ms: int = Field(0, ge=0, le=10_000, description="Extra wait after the page loaded, for late scripts")
    screenshot: bool = False
    max_chars: int = Field(20_000, ge=200, le=100_000)


class Link(BaseModel):
    text: str
    href: str


class Blocked(BaseModel):
    url: str
    reason: str


class BrowseResponse(BaseModel):
    final_url: str
    status: int
    title: str
    text: str
    truncated: bool
    links: list[Link]
    screenshot_png_base64: str | None = None
    blocked: list[Blocked]


engine = Engine()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await engine.start()
    try:
        yield
    finally:
        await engine.stop()


app = FastAPI(title="Virelo browser", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(BrowseError)
async def _browse_error(_: Request, e: BrowseError) -> JSONResponse:
    headers = {"Retry-After": "5"} if e.status == 503 else None
    return JSONResponse({"detail": e.detail, "blocked": e.blocked}, status_code=e.status, headers=headers)


@app.post("/v1/browse", response_model=BrowseResponse)
async def browse(req: BrowseRequest) -> dict:
    return await engine.browse(
        req.url, wait_ms=req.wait_ms, screenshot=req.screenshot, max_chars=req.max_chars
    )


@app.get("/health")
async def health() -> JSONResponse:
    h = engine.health()
    return JSONResponse(h, status_code=200 if h["status"] == "ok" else 503)
