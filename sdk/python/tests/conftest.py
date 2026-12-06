# SPDX-License-Identifier: AGPL-3.0-or-later
"""A tiny in-memory fake of the Virelo API, served through httpx.MockTransport."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

import httpx
import pytest

BASE = "https://virelo.test"
KEY = "vk_test_key"
WS = "11111111-1111-1111-1111-111111111111"

Handler = Callable[[httpx.Request, re.Match], httpx.Response]


class FakeAPI:
    def __init__(self) -> None:
        self.routes: list[tuple[str, re.Pattern, Handler]] = []
        self.requests: list[httpx.Request] = []

    def on(self, method: str, pattern: str, handler: Handler | dict | list | int) -> None:
        if not callable(handler):
            value = handler
            if isinstance(value, int):
                handler = lambda req, m, v=value: httpx.Response(v)  # noqa: E731
            else:
                handler = lambda req, m, v=value: httpx.Response(200, json=v)  # noqa: E731
        self.routes.insert(0, (method, re.compile(f"^{pattern}$"), handler))

    def sequence(self, method: str, pattern: str, responses: list[httpx.Response | Exception]) -> None:
        it = iter(responses)

        def handler(req, m):
            r = next(it)
            if isinstance(r, Exception):
                raise r
            return r

        self.on(method, pattern, handler)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for method, pat, handler in self.routes:
            m = pat.match(request.url.path)
            if m and method == request.method:
                return handler(request, m)
        return httpx.Response(404, json={"detail": f"no fake route for {request.method} {request.url.path}"})

    def last(self, method: str, path_re: str) -> httpx.Request:
        for r in reversed(self.requests):
            if r.method == method and re.search(path_re, r.url.path):
                return r
        raise AssertionError(f"no {method} {path_re}")

    def json_of(self, request: httpx.Request) -> Any:
        return json.loads(request.content)


def sse(*events: tuple[int | None, dict]) -> bytes:
    out = b": keep-alive\n\n"
    for eid, data in events:
        head = f"id: {eid}\n" if eid is not None else ""
        out += f"{head}data: {json.dumps(data)}\n\n".encode()
    return out


RUN = {
    "id": "run-1",
    "conversation_id": "conv-1",
    "status": "running",
    "model": "m",
    "usage": None,
    "error": "",
    "created_at": "2026-01-01T00:00:00+00:00",
    "started_at": None,
    "finished_at": None,
}


@pytest.fixture(autouse=True)
def no_keychain(monkeypatch, tmp_path):
    """Tests never touch this computer's keychain or CLI config; tests that need a keychain fake one."""
    from virelo import credentials

    monkeypatch.setattr(credentials, "_keyring", lambda: None)
    monkeypatch.setenv("VIRELO_CONFIG", str(tmp_path / "config.json"))
    for v in ("VIRELO_INFERENCE_KEY",):
        monkeypatch.delenv(v, raising=False)


@pytest.fixture
def api(monkeypatch, tmp_path) -> FakeAPI:
    # Isolate from the developer's environment and config file.
    for v in ("VIRELO_BASE_URL", "VIRELO_API_KEY", "VIRELO_WORKSPACE"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("VIRELO_CONFIG", str(tmp_path / "config.json"))
    fake = FakeAPI()
    fake.on(
        "GET", "/api/workspaces", [{"id": WS, "name": "Main", "role": "owner", "created_at": None, "member_count": 1}]
    )
    return fake


@pytest.fixture
def client(api):
    from virelo import Client

    c = Client(BASE, KEY, transport=httpx.MockTransport(api))
    c._sleep = lambda s: None  # no real backoff in tests
    yield c
    c.close()


@pytest.fixture
async def aclient(api):
    from virelo import AsyncClient

    c = AsyncClient(BASE, KEY, transport=httpx.MockTransport(api))

    async def no_sleep(s):
        return None

    c._sleep = no_sleep
    yield c
    await c.aclose()
