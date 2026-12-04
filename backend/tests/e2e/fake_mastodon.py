# SPDX-License-Identifier: AGPL-3.0-or-later
"""A tiny Mastodon-compatible server for the social end-to-end test. Never a real platform.

It implements just what Virelo uses: app registration, OAuth authorization (with PKCE) and token exchange,
verify_credentials, the instance limits, media upload, statuses (with Idempotency-Key), status counts and token
revocation. It runs in a thread inside the test container, so Virelo's worker reaches it over the private
Docker network once an administrator has allow-listed its address.

Test control: `fail_next` makes the next N status posts answer 503 (to exercise retries).
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Self
from urllib.parse import urlencode

import uvicorn
from fastapi import FastAPI, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse


@dataclass
class State:
    base: str = ""
    apps: dict[str, dict[str, str]] = field(default_factory=dict)
    codes: dict[str, dict[str, str]] = field(default_factory=dict)
    tokens: set[str] = field(default_factory=set)
    revoked: list[str] = field(default_factory=list)
    media: dict[str, dict[str, Any]] = field(default_factory=dict)
    statuses: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_key: dict[str, str] = field(default_factory=dict)
    status_requests: list[dict[str, Any]] = field(default_factory=list)
    fail_next: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


def build(state: State) -> FastAPI:
    app = FastAPI()

    def auth(authorization: str | None) -> str:
        token = (authorization or "").removeprefix("Bearer ").strip()
        if token not in state.tokens:
            raise HTTPException(401, "The access token is invalid")
        return token

    @app.post("/api/v1/apps")
    async def register(client_name: str = Form(), redirect_uris: str = Form(), scopes: str = Form(""),
                       website: str = Form("")) -> dict:  # fmt: skip
        cid, sec = secrets.token_urlsafe(16), secrets.token_urlsafe(24)
        state.apps[cid] = {
            "secret": sec,
            "redirect_uri": redirect_uris,
            "scopes": scopes,
            "name": client_name,
        }
        return {
            "id": "1",
            "name": client_name,
            "client_id": cid,
            "client_secret": sec,
            "redirect_uri": redirect_uris,
        }

    @app.get("/oauth/authorize")
    async def authorize(request: Request):
        q = request.query_params
        client_id, redirect_uri = q.get("client_id", ""), q.get("redirect_uri", "")
        a = state.apps.get(client_id)
        if a is None or a["redirect_uri"] != redirect_uri:
            raise HTTPException(400, "unknown client or redirect")
        code = secrets.token_urlsafe(16)
        state.codes[code] = {"client_id": client_id, "challenge": q.get("code_challenge", ""),
                             "redirect_uri": redirect_uri}  # fmt: skip
        # The person "approves" at once and the browser is sent back to Virelo.
        return RedirectResponse(
            f"{redirect_uri}?{urlencode({'code': code, 'state': q.get('state', '')})}", 302
        )

    @app.post("/oauth/token")
    async def token(grant_type: str = Form(), code: str = Form(""), client_id: str = Form(),
                    client_secret: str = Form(), redirect_uri: str = Form(""), code_verifier: str = Form(""),
                    scope: str = Form("")) -> dict:  # fmt: skip
        c = state.codes.pop(code, None)
        a = state.apps.get(client_id)
        if grant_type != "authorization_code" or c is None or a is None or a["secret"] != client_secret:
            raise HTTPException(400, "invalid_grant")
        if c["redirect_uri"] != redirect_uri:
            raise HTTPException(400, "redirect mismatch")
        if c["challenge"]:
            digest = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=")
            if digest.decode() != c["challenge"]:
                raise HTTPException(400, "PKCE verification failed")
        tok = secrets.token_urlsafe(24)
        state.tokens.add(tok)
        return {"access_token": tok, "token_type": "Bearer", "scope": scope, "created_at": int(time.time())}

    @app.post("/oauth/revoke")
    async def revoke(token: str = Form(), client_id: str = Form(), client_secret: str = Form("")) -> dict:
        state.tokens.discard(token)
        state.revoked.append(token)
        return {}

    @app.get("/api/v1/accounts/verify_credentials")
    async def me(authorization: str | None = Header(None)) -> dict:
        auth(authorization)
        return {"id": "109", "username": "alice", "acct": "alice", "display_name": "Alice Fake",
                "url": f"{state.base}/@alice", "avatar": f"{state.base}/avatar.png"}  # fmt: skip

    @app.get("/api/v2/instance")
    async def instance() -> dict:
        return {"domain": "fake.test", "configuration": {"statuses": {"max_characters": 500}}}

    @app.post("/api/v2/media")
    async def media(file: UploadFile, description: str = Form(""), authorization: str | None = Header(None)):
        auth(authorization)
        data = await file.read()
        mid = str(len(state.media) + 1)
        state.media[mid] = {"bytes": len(data), "type": file.content_type, "description": description,
                            "head": data[:4]}  # fmt: skip
        return {"id": mid, "type": "image", "url": f"{state.base}/media/{mid}", "description": description}

    @app.post("/api/v1/statuses")
    async def post_status(request: Request, authorization: str | None = Header(None),
                          idempotency_key: str | None = Header(None)):  # fmt: skip
        auth(authorization)
        body = await request.json()
        with state.lock:
            state.status_requests.append({"body": body, "idempotency_key": idempotency_key})
            if state.fail_next > 0:
                state.fail_next -= 1
                return JSONResponse({"error": "Service temporarily unavailable"}, status_code=503)
            if idempotency_key and idempotency_key in state.by_key:
                return state.statuses[state.by_key[idempotency_key]]
            sid = str(110000 + len(state.statuses))
            st = {"id": sid, "url": f"{state.base}/@alice/{sid}", "content": body.get("status", ""),
                  "visibility": body.get("visibility"), "media_ids": body.get("media_ids", []),
                  "favourites_count": 0, "reblogs_count": 0, "replies_count": 0}  # fmt: skip
            state.statuses[sid] = st
            if idempotency_key:
                state.by_key[idempotency_key] = sid
        return st

    @app.get("/api/v1/statuses/{sid}")
    async def get_status(sid: str, authorization: str | None = Header(None)) -> dict:
        auth(authorization)
        st = state.statuses.get(sid)
        if st is None:
            raise HTTPException(404, "Record not found")
        return {**st, "favourites_count": 7, "reblogs_count": 3, "replies_count": 2}

    return app


def own_ip(peer: str = "postgres", port: int = 5432) -> str:
    """This container's address on the backend network, which the API and the worker are both on (Traefik is
    only on the edge network, which the worker cannot reach). No packet is sent: a UDP connect only picks the
    route."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((socket.gethostbyname(peer), port))
        return s.getsockname()[0]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]


class FakeMastodon:
    def __init__(self) -> None:
        self.state = State()
        self.ip, self.port = own_ip(), free_port()
        self.state.base = f"http://{self.ip}:{self.port}"
        cfg = uvicorn.Config(build(self.state), host="0.0.0.0", port=self.port, log_level="warning")
        self.server = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def base(self) -> str:
        return self.state.base

    @property
    def host(self) -> str:
        return f"{self.ip}:{self.port}"

    def __enter__(self) -> Self:
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("fake Mastodon did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)
