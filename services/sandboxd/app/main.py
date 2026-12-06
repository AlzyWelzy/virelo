# SPDX-License-Identifier: AGPL-3.0-or-later
"""sandboxd HTTP API. Internal only: reachable from the Virelo API and worker on the `virelo_sandbox` network.

POST   /v1/projects/{id}/sandbox      ensure the project's sandbox is running  {workspace_id, network, image?}
GET    /v1/projects/{id}/sandbox      status (404 when not running)
DELETE /v1/projects/{id}/sandbox      stop and remove the sandbox (the project files stay)
DELETE /v1/projects/{id}              remove the sandbox and the project directory
GET    /v1/projects/{id}/usage        disk usage of the project directory
POST   /v1/projects/{id}/exec         run one command  {sandbox, argv, stdin_b64?, cwd?, env?, timeout_s?, ...}
POST   /v1/projects/{id}/git/clone    clone a public or token-authenticated https repository into an empty project
POST   /v1/projects/{id}/git/push     push one branch to an https remote with a token
WS     /v1/projects/{id}/tty          interactive terminal (binary frames; text frames carry JSON resize messages)
GET    /health

Request bodies are strict (unknown fields are rejected), so a caller cannot pass container settings such as
mounts, devices or privileges: sandboxd builds every container itself (see app/spec.py).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.config import Config, get_config
from app.docker import Docker, DockerError
from app.manager import Busy, Manager, NotFound, QuotaExceeded
from app.spec import PolicyError, check_uuid

logging.basicConfig(
    level=os.environ.get("SANDBOXD_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("sandboxd")
# Every Docker API call would otherwise be logged (the reaper alone polls every few seconds).
logging.getLogger("httpx").setLevel(logging.WARNING)

MAX_STDIN = 12 * 1024 * 1024


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SandboxIn(_Strict):
    workspace_id: str
    network: bool = False
    image: str | None = Field(default=None, max_length=40)


class ExecIn(_Strict):
    sandbox: SandboxIn
    argv: list[Annotated[str, Field(max_length=65536)]] = Field(min_length=1, max_length=256)
    stdin_b64: str | None = Field(default=None, max_length=(MAX_STDIN * 4) // 3 + 8)
    cwd: str = Field(default="/workspace", max_length=1024)
    env: dict[str, str] = Field(default_factory=dict)
    timeout_s: int = Field(default=60, ge=1, le=24 * 3600)
    max_output: int | None = Field(default=None, ge=1024)
    allow_over_quota: bool = False


class CloneIn(_Strict):
    workspace_id: str
    url: str = Field(max_length=2000)
    branch: str | None = Field(default=None, max_length=200)
    depth: int | None = Field(default=None, ge=1, le=100000)
    token: str | None = Field(default=None, max_length=1000)
    username: str | None = Field(default=None, max_length=100)


class PushIn(_Strict):
    workspace_id: str
    url: str = Field(max_length=2000)
    branch: str = Field(max_length=200)
    token: str | None = Field(default=None, max_length=1000)
    username: str | None = Field(default=None, max_length=100)


def resize_size(ctl: dict) -> tuple[int, int] | None:
    """(rows, cols) of a terminal resize message, with the same bounds as when the terminal opens; junk is
    ignored (None) instead of closing the terminal."""
    try:
        return max(5, min(int(ctl.get("rows", 30)), 500)), max(10, min(int(ctl.get("cols", 100)), 1000))
    except (TypeError, ValueError, OverflowError):
        return None


def build_app(cfg: Config | None = None, docker: Docker | None = None, *, reaper: bool = True) -> FastAPI:
    cfg = cfg or get_config()
    docker = docker or Docker(cfg.docker_url, cfg.docker_api)
    mgr = Manager(cfg, docker)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if not cfg.token:
            log.warning("SANDBOXD_TOKEN_FILE is not set: relying on network isolation alone")
        task = asyncio.create_task(mgr.reaper()) if reaper else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await docker.aclose()

    app = FastAPI(title="Virelo sandboxd", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.manager = mgr
    app.state.config = cfg

    def _authorized(value: str | None) -> bool:
        if not cfg.token:
            return True
        given = (value or "").removeprefix("Bearer ").strip()
        return hmac.compare_digest(given.encode(), cfg.token.encode())

    async def auth(authorization: str | None = Header(default=None)) -> None:
        if not _authorized(authorization):
            raise HTTPException(401, "unauthorized")

    @app.exception_handler(PolicyError)
    async def _policy(_: Request, e: PolicyError) -> JSONResponse:
        return JSONResponse({"detail": str(e), "code": "policy"}, status_code=400)

    @app.exception_handler(Busy)
    async def _busy(_: Request, e: Busy) -> JSONResponse:
        return JSONResponse(
            {"detail": str(e), "code": "busy"}, status_code=503, headers={"Retry-After": "30"}
        )

    @app.exception_handler(QuotaExceeded)
    async def _quota(_: Request, e: QuotaExceeded) -> JSONResponse:
        return JSONResponse({"detail": str(e), "code": "quota"}, status_code=507)

    @app.exception_handler(NotFound)
    async def _nf(_: Request, e: NotFound) -> JSONResponse:
        return JSONResponse({"detail": str(e) or "not found"}, status_code=404)

    @app.exception_handler(DockerError)
    async def _docker(_: Request, e: DockerError) -> JSONResponse:
        log.warning("docker error: %s", e)
        return JSONResponse(
            {"detail": "The sandbox runtime reported an error.", "code": "runtime"}, status_code=502
        )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        try:
            ok = await docker.ping()
        except Exception:
            ok = False
        if not ok:
            raise HTTPException(503, "docker proxy unreachable")
        return {"ok": True}

    @app.post("/v1/projects/{project_id}/sandbox", dependencies=[Depends(auth)])
    async def ensure(project_id: str, body: SandboxIn) -> dict[str, Any]:
        return await mgr.ensure(project_id, body.workspace_id, network=body.network, image=body.image)

    @app.get("/v1/projects/{project_id}/sandbox", dependencies=[Depends(auth)])
    async def status(project_id: str) -> dict[str, Any]:
        st = await mgr.status(project_id)
        if not st:
            raise NotFound("no sandbox")
        return st

    @app.delete("/v1/projects/{project_id}/sandbox", dependencies=[Depends(auth)])
    async def stop(project_id: str) -> dict[str, Any]:
        return {"stopped": await mgr.stop(project_id)}

    @app.delete("/v1/projects/{project_id}", dependencies=[Depends(auth)])
    async def delete_project(project_id: str) -> dict[str, Any]:
        await mgr.delete_project(project_id)
        return {"deleted": True}

    @app.get("/v1/projects/{project_id}/usage", dependencies=[Depends(auth)])
    async def usage(project_id: str) -> dict[str, Any]:
        used = await mgr.disk_usage(project_id, max_age=0)
        return {"bytes": used, "quota_bytes": mgr.quota_bytes()}

    @app.post("/v1/projects/{project_id}/exec", dependencies=[Depends(auth)])
    async def run(project_id: str, body: ExecIn) -> dict[str, Any]:
        stdin = None
        if body.stdin_b64 is not None:
            try:
                stdin = base64.b64decode(body.stdin_b64, validate=True)
            except (binascii.Error, ValueError) as e:
                raise PolicyError("stdin_b64 is not valid base64") from e
            if len(stdin) > MAX_STDIN:
                raise PolicyError("stdin is too large")
        res = await mgr.exec(
            project_id,
            body.sandbox.workspace_id,
            body.argv,
            network=body.sandbox.network,
            image=body.sandbox.image,
            stdin=stdin,
            timeout_s=body.timeout_s,
            max_output=body.max_output,
            cwd=body.cwd,
            env=body.env,
            allow_over_quota=body.allow_over_quota,
        )
        return res.as_dict()

    @app.post("/v1/projects/{project_id}/git/clone", dependencies=[Depends(auth)])
    async def clone(project_id: str, body: CloneIn) -> dict[str, Any]:
        res = await mgr.git(
            "clone",
            project_id,
            body.workspace_id,
            url=body.url,
            branch=body.branch,
            depth=body.depth,
            token=body.token,
            username=body.username,
        )
        return res.as_dict()

    @app.post("/v1/projects/{project_id}/git/push", dependencies=[Depends(auth)])
    async def push(project_id: str, body: PushIn) -> dict[str, Any]:
        res = await mgr.git(
            "push",
            project_id,
            body.workspace_id,
            url=body.url,
            branch=body.branch,
            token=body.token,
            username=body.username,
        )
        return res.as_dict()

    def _tty_env(raw: str | None) -> dict[str, str]:
        """The project's variables for a terminal, sent by the API in a header (not the URL, which is logged)."""
        if not raw:
            return {}
        try:
            env = json.loads(base64.b64decode(raw, validate=True))
        except (binascii.Error, ValueError) as e:
            raise PolicyError("invalid environment header") from e
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            raise PolicyError("invalid environment header")
        return env

    @app.websocket("/v1/projects/{project_id}/relay")
    async def relay(
        ws: WebSocket,
        project_id: str,
        workspace_id: str = Query(...),
        network: bool = Query(False),
        port: int = Query(..., ge=1, le=65535),
    ) -> None:
        """Binary frames both ways: the bytes of one TCP connection to 127.0.0.1:port in the sandbox. A text
        frame {"type": "error", "message"} reports that nothing listens there (or the relay failed)."""
        if not _authorized(ws.headers.get("authorization")):
            await ws.close(code=4401)
            return
        try:
            check_uuid(project_id, "project id")
            name, stream = await mgr.open_relay(project_id, workspace_id, network=network, port=port)
        except (PolicyError, QuotaExceeded, Busy) as e:
            await ws.accept()
            await ws.send_text(json.dumps({"type": "error", "message": str(e)}))
            await ws.close(code=4400)
            return
        except DockerError:
            await ws.accept()
            await ws.send_text(json.dumps({"type": "error", "message": "The sandbox could not be started."}))
            await ws.close(code=4502)
            return
        await ws.accept()

        async def to_client() -> None:
            err = b""
            async for kind, data in stream.frames():
                if kind == 2:
                    err = (err + data)[-2000:]
                    continue
                await ws.send_bytes(data)
                mgr.touch(name)
            if err:
                msg = err.decode("utf-8", "replace").strip()
                await ws.send_text(json.dumps({"type": "error", "message": msg}))

        async def from_client() -> None:
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    return
                if msg.get("bytes"):
                    await stream.send(msg["bytes"])
                    mgr.touch(name)

        tasks = [asyncio.create_task(to_client()), asyncio.create_task(from_client())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except WebSocketDisconnect:
            pass
        finally:
            for t in tasks:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            await mgr.close_relay(name, stream)
            with contextlib.suppress(Exception):
                await ws.close()

    @app.websocket("/v1/projects/{project_id}/tty")
    async def tty(
        ws: WebSocket,
        project_id: str,
        workspace_id: str = Query(...),
        network: bool = Query(False),
        cols: int = Query(100),
        rows: int = Query(30),
        cwd: str = Query("/workspace", max_length=1024),
    ) -> None:
        if not _authorized(ws.headers.get("authorization")):
            await ws.close(code=4401)
            return
        try:
            check_uuid(project_id, "project id")
            env = _tty_env(ws.headers.get("x-sandbox-env"))
            name, exec_id, stream = await mgr.open_tty(
                project_id, workspace_id, network=network, cols=cols, rows=rows, cwd=cwd, env=env
            )
        except (PolicyError, QuotaExceeded, Busy) as e:
            await ws.accept()
            await ws.send_text(json.dumps({"type": "error", "message": str(e)}))
            await ws.close(code=4400)
            return
        except DockerError:
            await ws.accept()
            await ws.send_text(json.dumps({"type": "error", "message": "The sandbox could not be started."}))
            await ws.close(code=4502)
            return
        await ws.accept()

        async def to_client() -> None:
            async for _, data in stream.frames():
                await ws.send_bytes(data)
                mgr.touch(name)

        async def from_client() -> None:
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    return
                if msg.get("bytes"):
                    await stream.send(msg["bytes"])
                    mgr.touch(name)
                elif msg.get("text"):
                    try:
                        ctl = json.loads(msg["text"])
                    except ValueError:
                        continue
                    if not isinstance(ctl, dict):
                        continue
                    if ctl.get("type") == "resize":
                        if (size := resize_size(ctl)) is not None:
                            with contextlib.suppress(Exception):
                                await docker.exec_resize(exec_id, *size)
                    elif ctl.get("type") == "input" and isinstance(ctl.get("data"), str):
                        await stream.send(ctl["data"].encode())

        tasks = [asyncio.create_task(to_client()), asyncio.create_task(from_client())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except WebSocketDisconnect:
            pass
        finally:
            for t in tasks:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            await mgr.close_tty(name, stream)
            with contextlib.suppress(Exception):
                await ws.close()

    return app


app = build_app() if os.environ.get("SANDBOXD_NO_AUTOAPP") != "1" else None
