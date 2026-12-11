# SPDX-License-Identifier: AGPL-3.0-or-later
"""Asyncio client: the same resources and methods as `virelo.Client`, awaited."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from virelo._core import (
    DEFAULT_TIMEOUT,
    DIRECT_UPLOAD_MAX,
    APIConnectionError,
    ConflictError,
    SSEParser,
    VireloError,
    backoff_seconds,
    default_headers,
    error_from_response,
    path_id,
    resolve_settings,
    should_retry,
)
from virelo.client import FileInput, ProgressFn, _source
from virelo.models import (
    Asset,
    ChatResult,
    Checkpoint,
    Chunk,
    CodeProject,
    CodeSession,
    Collection,
    Conversation,
    ConversationDetail,
    Document,
    EnvVar,
    Event,
    EventType,
    Job,
    JobKind,
    Me,
    Message,
    Port,
    Process,
    Run,
    RunEvent,
    SearchHit,
    Team,
    Upload,
    Webhook,
    WebhookDelivery,
    Workspace,
)


class AsyncClient:
    """Asyncio Virelo API client. Arguments as for `virelo.Client`; use `async with AsyncClient() as c:`."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        workspace_id: str | None = None,
        timeout: float | httpx.Timeout = DEFAULT_TIMEOUT,
        max_retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        st = resolve_settings(base_url, api_key, workspace_id)
        self.base_url = st.base_url
        self.api_key = st.api_key
        self.max_retries = max(0, max_retries)
        self._default_ws = st.workspace_id
        self._http = httpx.AsyncClient(
            base_url=st.base_url,
            headers=default_headers(st.api_key),
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
        )
        self.workspaces = Workspaces(self)
        self.conversations = Conversations(self)
        self.runs = Runs(self)
        self.chat = Chat(self)
        self.assets = Assets(self)
        self.jobs = Jobs(self)
        self.knowledge = Knowledge(self)
        self.webhooks = Webhooks(self)
        self.events = Events(self)
        self.coding = Coding(self)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> AsyncClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def _sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    async def request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        method = method.upper()
        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            try:
                r = await self._http.request(method, path, **kw)
            except httpx.TransportError as e:
                if not last and should_retry(method, None, e):
                    await self._sleep(backoff_seconds(attempt))
                    continue
                raise APIConnectionError(f"Could not reach {self.base_url}: {e}") from e
            if r.status_code < 400:
                return r
            if not last and should_retry(method, r.status_code, None):
                await self._sleep(backoff_seconds(attempt, r.headers.get("retry-after")))
                continue
            raise error_from_response(r)
        raise AssertionError("unreachable")

    async def _json(self, method: str, path: str, **kw: Any) -> Any:
        r = await self.request(method, path, **kw)
        return None if r.status_code == 204 or not r.content else r.json()

    async def me(self) -> Me:
        return Me.from_dict(await self._json("GET", "/api/auth/me"))

    async def workspace_id(self, workspace_id: str | Workspace | None = None) -> str:
        if workspace_id:
            return path_id(workspace_id)
        if not self._default_ws:
            ws = await self.workspaces.list()
            if not ws:
                raise VireloError("This account has no workspace.")
            self._default_ws = ws[0].id
        return self._default_ws


class _Resource:
    def __init__(self, client: AsyncClient) -> None:
        self._c = client


class Workspaces(_Resource):
    async def list(self) -> list[Workspace]:
        return Workspace.from_list(await self._c._json("GET", "/api/workspaces"))

    async def get(self, workspace_id: str) -> Workspace:
        return Workspace.from_dict(await self._c._json("GET", f"/api/workspaces/{path_id(workspace_id)}"))

    async def create(self, name: str) -> Workspace:
        return Workspace.from_dict(await self._c._json("POST", "/api/workspaces", json={"name": name}))


class Conversations(_Resource):
    async def list(self, workspace_id: str | None = None, *, limit: int = 100) -> list[Conversation]:
        ws = await self._c.workspace_id(workspace_id)
        return Conversation.from_list(
            await self._c._json("GET", f"/api/workspaces/{ws}/conversations", params={"limit": limit})
        )

    async def create(self, workspace_id: str | None = None, *, title: str = "New conversation") -> Conversation:
        ws = await self._c.workspace_id(workspace_id)
        return Conversation.from_dict(
            await self._c._json("POST", f"/api/workspaces/{ws}/conversations", json={"title": title})
        )

    async def get(self, conversation_id: str) -> ConversationDetail:
        return ConversationDetail.from_dict(
            await self._c._json("GET", f"/api/conversations/{path_id(conversation_id)}")
        )

    async def rename(self, conversation_id: str, title: str) -> Conversation:
        return Conversation.from_dict(
            await self._c._json("PATCH", f"/api/conversations/{path_id(conversation_id)}", json={"title": title})
        )

    async def delete(self, conversation_id: str) -> None:
        await self._c._json("DELETE", f"/api/conversations/{path_id(conversation_id)}")


class Runs(_Resource):
    async def get(self, run_id: str) -> Run:
        return Run.from_dict(await self._c._json("GET", f"/api/runs/{path_id(run_id)}"))

    async def cancel(self, run_id: str) -> None:
        await self._c._json("POST", f"/api/runs/{path_id(run_id)}/cancel")

    async def events(
        self, run_id: str, *, last_event_id: str | None = None, reconnects: int = 5
    ) -> AsyncIterator[RunEvent]:
        """Stream a run's events until `done`, reconnecting (with Last-Event-ID) after a dropped connection."""
        rid, last, failures = path_id(run_id), last_event_id, 0
        while True:
            headers = {"Accept": "text/event-stream"}
            if last:
                headers["Last-Event-ID"] = last
            try:
                async with self._c._http.stream(
                    "GET", f"/api/runs/{rid}/events", headers=headers, timeout=httpx.Timeout(90.0, connect=10.0)
                ) as r:
                    if r.status_code >= 400:
                        await r.aread()
                        raise error_from_response(r)
                    parser = SSEParser()
                    async for line in r.aiter_lines():
                        msg = parser.feed_line(line)
                        if msg is None:
                            continue
                        ev = RunEvent.from_dict(json.loads(msg.data))
                        ev.event_id = msg.id
                        if msg.id:
                            last = msg.id
                        failures = 0
                        yield ev
                        if ev.type == "done":
                            return
            except httpx.TransportError as e:
                failures += 1
                if failures > reconnects:
                    raise APIConnectionError(f"Lost the event stream of run {rid}: {e}") from e
                await self._c._sleep(backoff_seconds(failures))
                continue
            failures += 1
            if failures > reconnects:
                return

    async def wait(self, run_id: str, *, timeout: float = 600, poll_interval: float = 1.0) -> Run:
        deadline = time.monotonic() + timeout
        while True:
            run = await self.get(run_id)
            if run.done:
                return run
            if time.monotonic() > deadline:
                raise TimeoutError(f"Run {path_id(run_id)} is still {run.status} after {timeout:g}s")
            await self._c._sleep(poll_interval)


class AsyncChatStream:
    """`async for ev in stream`: the turn's events; `text` accumulates the answer."""

    def __init__(self, client: AsyncClient, conversation_id: str, message: Message, run: Run) -> None:
        self._c = client
        self.conversation_id = conversation_id
        self.message = message
        self.run = run
        self.text = ""
        self.events: list[RunEvent] = []

    async def __aiter__(self) -> AsyncIterator[RunEvent]:
        async for ev in self._c.runs.events(self.run.id):
            self.events.append(ev)
            if ev.type == "text":
                self.text += ev.delta
            elif ev.type == "done" and ev.run is not None:
                self.run = ev.run
            yield ev

    async def until_done(self) -> AsyncChatStream:
        async for _ in self:
            pass
        return self


class Chat(_Resource):
    async def send(self, conversation_id: str, content: str) -> tuple[Message, Run]:
        d = await self._c._json(
            "POST", f"/api/conversations/{path_id(conversation_id)}/messages", json={"content": content}
        )
        return Message.from_dict(d["message"]), Run.from_dict(d["run"])

    async def stream(
        self,
        content: str,
        *,
        conversation_id: str | None = None,
        workspace_id: str | None = None,
        title: str | None = None,
    ) -> AsyncChatStream:
        if conversation_id is None:
            conv = await self._c.conversations.create(workspace_id, title=title or " ".join(content.split())[:80])
            conversation_id = conv.id
        msg, run = await self.send(conversation_id, content)
        return AsyncChatStream(self._c, path_id(conversation_id), msg, run)

    async def ask(
        self, content: str, *, conversation_id: str | None = None, workspace_id: str | None = None
    ) -> ChatResult:
        s = await (await self.stream(content, conversation_id=conversation_id, workspace_id=workspace_id)).until_done()
        run = s.run if s.run.done else await self._c.runs.wait(s.run.id)
        answer = s.text
        if run.status == "succeeded":
            conv = await self._c.conversations.get(s.conversation_id)
            saved = [m for m in conv.messages if m.run_id == run.id and m.role == "assistant"]
            if saved:
                answer = saved[-1].content
        return ChatResult(s.conversation_id, run, answer, s.events)


class Assets(_Resource):
    async def list(
        self,
        workspace_id: str | None = None,
        *,
        kind: str | None = None,
        query: str | None = None,
        limit: int = 50,
        before: str | None = None,
    ) -> list[Asset]:
        ws = await self._c.workspace_id(workspace_id)
        params = {k: v for k, v in {"kind": kind, "q": query, "limit": limit, "before": before}.items() if v}
        return Asset.from_list(await self._c._json("GET", f"/api/workspaces/{ws}/assets", params=params))

    async def get(self, asset_id: str) -> Asset:
        return Asset.from_dict(await self._c._json("GET", f"/api/assets/{path_id(asset_id)}"))

    async def download(self, asset_id: str, dest: str | os.PathLike[str] | None = None) -> bytes | Path:
        url = f"/api/assets/{path_id(asset_id)}/content"
        if dest is None:
            return (await self._c.request("GET", url, params={"download": "true"})).content
        path = Path(dest)
        async with self._c._http.stream("GET", url, params={"download": "true"}) as r:
            if r.status_code >= 400:
                await r.aread()
                raise error_from_response(r)
            with path.open("wb") as f:
                async for chunk in r.aiter_bytes():
                    f.write(chunk)
        return path

    async def rename(self, asset_id: str, name: str) -> Asset:
        return Asset.from_dict(await self._c._json("PATCH", f"/api/assets/{path_id(asset_id)}", json={"name": name}))

    async def delete(self, asset_id: str) -> None:
        await self._c._json("DELETE", f"/api/assets/{path_id(asset_id)}")

    async def upload(
        self,
        file: FileInput,
        workspace_id: str | None = None,
        *,
        name: str | None = None,
        mime: str | None = None,
        chunked: bool | None = None,
        on_progress: ProgressFn | None = None,
    ) -> Asset:
        ws = await self._c.workspace_id(workspace_id)
        read, size, fname = _source(file, name)
        if chunked is None:
            chunked = size > DIRECT_UPLOAD_MAX
        if not chunked:
            data = await asyncio.to_thread(read, 0, size)
            a = await self._c._json(
                "POST",
                f"/api/workspaces/{ws}/assets",
                files={"file": (fname, data, mime or "application/octet-stream")},
            )
            if on_progress:
                on_progress(size, size)
            return Asset.from_dict(a)
        up = Upload.from_dict(
            await self._c._json(
                "POST",
                f"/api/workspaces/{ws}/uploads",
                json={"name": fname, "size_bytes": size, "mime": mime or "application/octet-stream"},
            )
        )
        return await self._send_parts(up, read, on_progress)

    async def upload_status(self, upload_id: str) -> Upload:
        return Upload.from_dict(await self._c._json("GET", f"/api/uploads/{path_id(upload_id)}"))

    async def resume_upload(self, upload_id: str, file: FileInput, *, on_progress: ProgressFn | None = None) -> Asset:
        read, _size, _ = _source(file, None)
        return await self._send_parts(await self.upload_status(upload_id), read, on_progress)

    async def abort_upload(self, upload_id: str) -> None:
        await self._c._json("DELETE", f"/api/uploads/{path_id(upload_id)}")

    async def _send_parts(self, up: Upload, read: Callable[[int, int], bytes], on_progress: ProgressFn | None) -> Asset:
        async def put(n: int) -> None:
            off = (n - 1) * up.part_size
            data = await asyncio.to_thread(read, off, min(up.part_size, up.size_bytes - off))
            await self._c.request(
                "PUT",
                f"/api/uploads/{up.id}/parts/{n}",
                content=data,
                headers={"Content-Type": "application/octet-stream"},
                timeout=httpx.Timeout(300.0, connect=10.0),
            )

        have = set(up.parts_received)
        sent = sum(min(up.part_size, up.size_bytes - (n - 1) * up.part_size) for n in have)
        for n in range(1, up.part_count + 1):
            if n in have:
                continue
            await put(n)
            sent += min(up.part_size, up.size_bytes - (n - 1) * up.part_size)
            if on_progress:
                on_progress(sent, up.size_bytes)
        for _ in range(2):
            try:
                return Asset.from_dict(
                    await self._c._json(
                        "POST", f"/api/uploads/{up.id}/complete", timeout=httpx.Timeout(300.0, connect=10.0)
                    )
                )
            except ConflictError as e:
                missing = (e.body or {}).get("detail", {}).get("missing") if isinstance(e.body, dict) else None
                if e.code != "parts_missing" or not missing:
                    raise
                for n in missing:
                    await put(int(n))
        raise VireloError(f"Upload {up.id} could not be completed")


class Jobs(_Resource):
    async def kinds(self) -> list[JobKind]:
        return JobKind.from_list(await self._c._json("GET", "/api/jobs/kinds"))

    async def submit(
        self, kind: str, input: dict[str, Any] | None = None, workspace_id: str | None = None, *, priority: int = 3
    ) -> Job:
        ws = await self._c.workspace_id(workspace_id)
        return Job.from_dict(
            await self._c._json(
                "POST", f"/api/workspaces/{ws}/jobs", json={"kind": kind, "input": input or {}, "priority": priority}
            )
        )

    async def list(
        self,
        workspace_id: str | None = None,
        *,
        kind: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[Job]:
        ws = await self._c.workspace_id(workspace_id)
        params = {k: v for k, v in {"kind": kind, "status": status, "limit": limit}.items() if v}
        return Job.from_list(await self._c._json("GET", f"/api/workspaces/{ws}/jobs", params=params))

    async def get(self, job_id: str) -> Job:
        return Job.from_dict(await self._c._json("GET", f"/api/jobs/{path_id(job_id)}"))

    async def cancel(self, job_id: str) -> None:
        await self._c._json("POST", f"/api/jobs/{path_id(job_id)}/cancel")

    async def wait(
        self,
        job_id: str,
        *,
        timeout: float = 3600,
        poll_interval: float = 2.0,
        on_update: Callable[[Job], None] | None = None,
    ) -> Job:
        deadline = time.monotonic() + timeout
        while True:
            job = await self.get(job_id)
            if on_update:
                on_update(job)
            if job.done:
                return job
            if time.monotonic() > deadline:
                raise TimeoutError(f"Job {path_id(job_id)} is still {job.status} after {timeout:g}s")
            await self._c._sleep(poll_interval)


class Knowledge(_Resource):
    async def collections(self, workspace_id: str | None = None) -> list[Collection]:
        ws = await self._c.workspace_id(workspace_id)
        return Collection.from_list(await self._c._json("GET", f"/api/workspaces/{ws}/knowledge"))

    async def create_collection(
        self, name: str, workspace_id: str | None = None, *, description: str = ""
    ) -> Collection:
        ws = await self._c.workspace_id(workspace_id)
        return Collection.from_dict(
            await self._c._json(
                "POST", f"/api/workspaces/{ws}/knowledge", json={"name": name, "description": description}
            )
        )

    async def delete_collection(self, collection_id: str) -> None:
        await self._c._json("DELETE", f"/api/knowledge/{path_id(collection_id)}")

    async def documents(self, collection_id: str) -> list[Document]:
        return Document.from_list(await self._c._json("GET", f"/api/knowledge/{path_id(collection_id)}/documents"))

    async def add_document(
        self,
        collection_id: str,
        *,
        asset_id: str | None = None,
        url: str | None = None,
        title: str | None = None,
    ) -> Document:
        body = {k: v for k, v in {"asset_id": asset_id and path_id(asset_id), "url": url, "title": title}.items() if v}
        return Document.from_dict(
            await self._c._json("POST", f"/api/knowledge/{path_id(collection_id)}/documents", json=body)
        )

    async def get_document(self, document_id: str) -> Document:
        return Document.from_dict(await self._c._json("GET", f"/api/knowledge/documents/{path_id(document_id)}"))

    async def chunks(self, document_id: str, *, offset: int = 0, limit: int = 50) -> list[Chunk]:
        return Chunk.from_list(
            await self._c._json(
                "GET",
                f"/api/knowledge/documents/{path_id(document_id)}/chunks",
                params={"offset": offset, "limit": limit},
            )
        )

    async def reindex(self, document_id: str) -> str:
        return (await self._c._json("POST", f"/api/knowledge/documents/{path_id(document_id)}/reindex"))["job_id"]

    async def delete_document(self, document_id: str) -> None:
        await self._c._json("DELETE", f"/api/knowledge/documents/{path_id(document_id)}")

    async def search(
        self,
        query: str,
        workspace_id: str | None = None,
        *,
        collection_ids: list[str] | None = None,
        k: int = 8,
        rerank: bool = True,
    ) -> list[SearchHit]:
        ws = await self._c.workspace_id(workspace_id)
        body: dict[str, Any] = {"query": query, "k": k, "rerank": rerank}
        if collection_ids:
            body["collection_ids"] = [path_id(c) for c in collection_ids]
        res = await self._c._json("POST", f"/api/workspaces/{ws}/knowledge/search", json=body)
        return SearchHit.from_list(res["results"])


class Webhooks(_Resource):
    async def event_types(self) -> list[EventType]:
        return EventType.from_list(await self._c._json("GET", "/api/webhooks/event-types"))

    async def list(self, workspace_id: str | None = None) -> list[Webhook]:
        ws = await self._c.workspace_id(workspace_id)
        return Webhook.from_list(await self._c._json("GET", f"/api/workspaces/{ws}/webhooks"))

    async def create(
        self,
        url: str,
        events: list[str] | None = None,
        workspace_id: str | None = None,
        *,
        name: str = "",
        secret: str | None = None,
        active: bool = True,
    ) -> Webhook:
        ws = await self._c.workspace_id(workspace_id)
        body: dict[str, Any] = {"url": url, "events": events or ["*"], "name": name, "active": active}
        if secret:
            body["secret"] = secret
        return Webhook.from_dict(await self._c._json("POST", f"/api/workspaces/{ws}/webhooks", json=body))

    async def get(self, webhook_id: str) -> Webhook:
        return Webhook.from_dict(await self._c._json("GET", f"/api/webhooks/{path_id(webhook_id)}"))

    async def update(
        self,
        webhook_id: str,
        *,
        url: str | None = None,
        events: list[str] | None = None,
        name: str | None = None,
        active: bool | None = None,
    ) -> Webhook:
        body = {
            k: v for k, v in {"url": url, "events": events, "name": name, "active": active}.items() if v is not None
        }
        return Webhook.from_dict(await self._c._json("PATCH", f"/api/webhooks/{path_id(webhook_id)}", json=body))

    async def delete(self, webhook_id: str) -> None:
        await self._c._json("DELETE", f"/api/webhooks/{path_id(webhook_id)}")

    async def rotate_secret(self, webhook_id: str) -> Webhook:
        return Webhook.from_dict(await self._c._json("POST", f"/api/webhooks/{path_id(webhook_id)}/rotate-secret"))

    async def ping(self, webhook_id: str) -> WebhookDelivery:
        return WebhookDelivery.from_dict(await self._c._json("POST", f"/api/webhooks/{path_id(webhook_id)}/ping"))

    async def deliveries(
        self, webhook_id: str, *, status: str | None = None, event_type: str | None = None, limit: int = 50
    ) -> list[WebhookDelivery]:
        params = {k: v for k, v in {"status": status, "event_type": event_type, "limit": limit}.items() if v}
        return WebhookDelivery.from_list(
            await self._c._json("GET", f"/api/webhooks/{path_id(webhook_id)}/deliveries", params=params)
        )

    async def delivery(self, delivery_id: str) -> WebhookDelivery:
        return WebhookDelivery.from_dict(await self._c._json("GET", f"/api/webhook-deliveries/{path_id(delivery_id)}"))

    async def redeliver(self, delivery_id: str) -> WebhookDelivery:
        return WebhookDelivery.from_dict(
            await self._c._json("POST", f"/api/webhook-deliveries/{path_id(delivery_id)}/redeliver")
        )


class Events(_Resource):
    async def list(
        self,
        workspace_id: str | None = None,
        *,
        type: str | None = None,
        after: str | None = None,
        limit: int = 50,
    ) -> list[Event]:
        ws = await self._c.workspace_id(workspace_id)
        params = {k: v for k, v in {"type": type, "after": after, "limit": limit}.items() if v}
        return Event.from_list(await self._c._json("GET", f"/api/workspaces/{ws}/events", params=params))


class Coding(_Resource):
    """Coding projects, their sessions (each an agent with its own branch and worktree) and project variables.

    See docs/CODING_SESSIONS.md. Follow a session's turn with `runs.events(run.id)`."""

    async def projects(self, workspace_id: str | None = None) -> list[CodeProject]:
        ws = await self._c.workspace_id(workspace_id)
        return CodeProject.from_list(await self._c._json("GET", f"/api/workspaces/{ws}/code/projects"))

    async def project(self, project_id: str) -> CodeProject:
        return CodeProject.from_dict(await self._c._json("GET", f"/api/code/projects/{path_id(project_id)}"))

    async def sessions(
        self, project_id: str, *, status: str = "active", query: str | None = None, limit: int = 50
    ) -> list[CodeSession]:
        """The project's sessions, most recently active first. `status` is active, archived or all."""
        params = {k: v for k, v in {"status": status, "q": query, "limit": limit}.items() if v}
        return CodeSession.from_list(
            await self._c._json("GET", f"/api/code/projects/{path_id(project_id)}/sessions", params=params)
        )

    async def create_session(
        self,
        project_id: str,
        title: str,
        *,
        base_branch: str | None = None,
        branch: str | None = None,
        prompt: str | None = None,
    ) -> tuple[CodeSession, Run | None]:
        """Start a session on a new branch from `base_branch` (default: the checkout's branch). With `prompt`
        the agent starts at once and the run is returned."""
        body = {
            k: v
            for k, v in {"title": title, "base_branch": base_branch, "branch": branch, "prompt": prompt}.items()
            if v
        }
        d = await self._c._json("POST", f"/api/code/projects/{path_id(project_id)}/sessions", json=body)
        return CodeSession.from_dict(d["session"]), Run.from_dict(d["run"]) if d.get("run") else None

    async def session(self, session_id: str) -> CodeSession:
        return CodeSession.from_dict(await self._c._json("GET", f"/api/code/sessions/{path_id(session_id)}"))

    async def rename_session(self, session_id: str, title: str) -> CodeSession:
        return CodeSession.from_dict(
            await self._c._json("PATCH", f"/api/code/sessions/{path_id(session_id)}", json={"title": title})
        )

    async def send(self, session_id: str, content: str) -> tuple[Message, Run]:
        """Give the session's agent an instruction; returns your message and the started run."""
        d = await self._c._json("POST", f"/api/code/sessions/{path_id(session_id)}/messages", json={"content": content})
        return Message.from_dict(d["message"]), Run.from_dict(d["run"])

    async def cancel(self, session_id: str) -> bool:
        """Stop the current turn; True if one was running."""
        return bool((await self._c._json("POST", f"/api/code/sessions/{path_id(session_id)}/cancel"))["stopped"])

    async def pause(self, session_id: str) -> Checkpoint:
        """Stop the current turn and save a checkpoint."""
        d = await self._c._json("POST", f"/api/code/sessions/{path_id(session_id)}/pause")
        return Checkpoint.from_dict(d["checkpoint"])

    async def resume(self, session_id: str, content: str | None = None) -> tuple[Message, Run]:
        """Start the next turn: `content`, or "continue where you left off"."""
        d = await self._c._json(
            "POST", f"/api/code/sessions/{path_id(session_id)}/resume", json={"content": content} if content else {}
        )
        return Message.from_dict(d["message"]), Run.from_dict(d["run"])

    async def changes(self, session_id: str, *, patch: bool = False) -> dict[str, Any]:
        """Files changed since the session started, the commit count, a summary, conflicts with the base branch
        (None when it is gone) and, with `patch`, the diff."""
        return await self._c._json(
            "GET", f"/api/code/sessions/{path_id(session_id)}/changes", params={"patch": "true" if patch else "false"}
        )

    async def checkpoints(self, session_id: str) -> list[Checkpoint]:
        return Checkpoint.from_list(await self._c._json("GET", f"/api/code/sessions/{path_id(session_id)}/checkpoints"))

    async def checkpoint(self, session_id: str, message: str = "Checkpoint") -> Checkpoint:
        return Checkpoint.from_dict(
            await self._c._json(
                "POST", f"/api/code/sessions/{path_id(session_id)}/checkpoints", json={"message": message}
            )
        )

    async def restore(self, session_id: str, checkpoint_id: str) -> dict[str, Any]:
        """Put the files back as they were at a checkpoint. The current state is saved first (`saved_before`)."""
        return await self._c._json(
            "POST",
            f"/api/code/sessions/{path_id(session_id)}/checkpoints/{quote(path_id(checkpoint_id), safe='')}/restore",
        )

    async def fork(self, session_id: str, title: str | None = None) -> CodeSession:
        """A new session from this one's files as they are now, with a copy of its conversation."""
        return CodeSession.from_dict(
            await self._c._json(
                "POST", f"/api/code/sessions/{path_id(session_id)}/fork", json={"title": title} if title else {}
            )
        )

    async def archive(self, session_id: str) -> CodeSession:
        return CodeSession.from_dict(await self._c._json("POST", f"/api/code/sessions/{path_id(session_id)}/archive"))

    async def unarchive(self, session_id: str) -> CodeSession:
        return CodeSession.from_dict(await self._c._json("POST", f"/api/code/sessions/{path_id(session_id)}/unarchive"))

    async def delete_session(self, session_id: str, *, keep_branch: bool = False) -> None:
        """Delete the session, its worktree, checkpoints and conversation, and its branch unless `keep_branch`."""
        await self._c._json(
            "DELETE",
            f"/api/code/sessions/{path_id(session_id)}",
            params={"keep_branch": "true"} if keep_branch else None,
        )

    async def env(self, project_id: str) -> list[EnvVar]:
        """The project's variable names (values are never returned)."""
        return EnvVar.from_list(await self._c._json("GET", f"/api/code/projects/{path_id(project_id)}/env"))

    async def set_env(self, project_id: str, name: str, value: str, *, secret: bool = True) -> EnvVar:
        """Set a variable for the project's commands and terminals; `secret` values are masked in output."""
        return EnvVar.from_dict(
            await self._c._json(
                "PUT",
                f"/api/code/projects/{path_id(project_id)}/env/{quote(name, safe='')}",
                json={"value": value, "secret": secret},
            )
        )

    async def delete_env(self, project_id: str, name: str) -> None:
        await self._c._json("DELETE", f"/api/code/projects/{path_id(project_id)}/env/{quote(name, safe='')}")

    # ---------------------------------------------------------------- coding teams (docs/CODING_TEAMS.md)

    async def teams(self, project_id: str, *, limit: int = 50) -> list[Team]:
        """The project's teams, most recently changed first (with `task_counts`, without tasks)."""
        return Team.from_list(
            await self._c._json("GET", f"/api/code/projects/{path_id(project_id)}/teams", params={"limit": limit})
        )

    async def create_team(
        self,
        project_id: str,
        title: str,
        goal: str,
        *,
        tasks: list[dict[str, Any]] | None = None,
        base_branch: str | None = None,
        max_parallel: int = 2,
        review: bool = True,
        qa_command: str = "",
        start: bool = True,
        models: dict[str, str] | None = None,
    ) -> Team:
        """Start a team on `goal`. Without `tasks` a planner splits the goal into tasks first. A task is a dict:
        key, role, title, instructions, owns (path patterns), and optionally acceptance, depends_on and attempts
        (1-3 agents try it at once; the best attempt is kept). With `start=False` the team waits (after planning)
        for `start_team`, so the plan can be read and changed. `models`: role (or planner, reviewer,
        integration) -> "local" or an external model id of the workspace."""
        body: dict[str, Any] = {
            "title": title,
            "goal": goal,
            "max_parallel": max_parallel,
            "review": review,
            "qa_command": qa_command,
            "start": start,
        }
        if tasks is not None:
            body["tasks"] = tasks
        if base_branch:
            body["base_branch"] = base_branch
        if models:
            body["models"] = models
        return Team.from_dict(await self._c._json("POST", f"/api/code/projects/{path_id(project_id)}/teams", json=body))

    async def team(self, team_id: str) -> Team:
        """A team with its tasks."""
        return Team.from_dict(await self._c._json("GET", f"/api/code/teams/{path_id(team_id)}"))

    async def set_team_tasks(self, team_id: str, tasks: list[dict[str, Any]]) -> Team:
        """Replace the plan of a team that has not started."""
        return Team.from_dict(
            await self._c._json("PUT", f"/api/code/teams/{path_id(team_id)}/tasks", json={"tasks": tasks})
        )

    async def start_team(self, team_id: str) -> Team:
        """Start a planned team, or carry on with one that needs attention."""
        return Team.from_dict(await self._c._json("POST", f"/api/code/teams/{path_id(team_id)}/start"))

    async def cancel_team(self, team_id: str) -> Team:
        """Stop the team, its agents and its unfinished tasks (branches and sessions stay)."""
        return Team.from_dict(await self._c._json("POST", f"/api/code/teams/{path_id(team_id)}/cancel"))

    async def rerun_team_qa(self, team_id: str) -> Team:
        """Run QA again once every task is merged."""
        return Team.from_dict(await self._c._json("POST", f"/api/code/teams/{path_id(team_id)}/qa"))

    async def retry_task(self, team_id: str, key: str, *, instructions: str | None = None, start: bool = True) -> Team:
        """Run a failed, blocked or cancelled task again in a new session; `instructions` are added to its own."""
        body: dict[str, Any] = {"start": start}
        if instructions:
            body["instructions"] = instructions
        return Team.from_dict(
            await self._c._json(
                "POST", f"/api/code/teams/{path_id(team_id)}/tasks/{quote(key, safe='')}/retry", json=body
            )
        )

    async def approve_task(self, team_id: str, key: str, *, start: bool = True) -> Team:
        """Approve a failed task's changes yourself: the team merges its branch as it is."""
        return Team.from_dict(
            await self._c._json(
                "POST",
                f"/api/code/teams/{path_id(team_id)}/tasks/{quote(key, safe='')}/approve",
                json={"start": start},
            )
        )

    async def set_team_models(self, team_id: str, models: dict[str, str]) -> Team:
        """Choose the models of the roles of a team that is not at work ("local", "default" or a model id)."""
        path = f"/api/code/teams/{path_id(team_id)}/models"
        return Team.from_dict(await self._c._json("PUT", path, json={"models": models}))

    async def merge_team(
        self,
        team_id: str,
        *,
        into: str | None = None,
        strategy: str = "merge",
        message: str | None = None,
        force: bool = False,
    ) -> Team:
        """Merge the team's branch into yours (`into`, default its base branch): a merge commit, or one commit
        with `strategy="squash"`. `force` merges a team that is not done. A conflict changes nothing."""
        body: dict[str, Any] = {"strategy": strategy, "force": force}
        if into:
            body["into"] = into
        if message:
            body["message"] = message
        return Team.from_dict(await self._c._json("POST", f"/api/code/teams/{path_id(team_id)}/merge", json=body))

    async def delete_team(self, team_id: str) -> None:
        """Delete a team that is not at work (its sessions and branches stay)."""
        await self._c._json("DELETE", f"/api/code/teams/{path_id(team_id)}")

    async def wait_team(
        self,
        team_id: str,
        *,
        timeout: float = 4 * 3600,
        poll_interval: float = 5.0,
        on_update: Callable[[Team], None] | None = None,
    ) -> Team:
        """Poll until the team stops working (planned, needs_attention, done, failed or cancelled)."""
        deadline = time.monotonic() + timeout
        while True:
            team = await self.team(team_id)
            if on_update:
                on_update(team)
            if team.stopped:
                return team
            if time.monotonic() > deadline:
                raise TimeoutError(f"Team {path_id(team_id)} is still {team.status} after {timeout:g}s")
            await self._c._sleep(poll_interval)

    # ---------------------------------------------------------------- background processes and previews

    def _sq(self, session: str | None) -> dict[str, str] | None:
        return {"session": session} if session else None

    async def processes(self, project_id: str, *, session: str | None = None) -> list[Process]:
        """The background processes of the project's checkout, or of a session's worktree, newest first."""
        return Process.from_list(
            await self._c._json("GET", f"/api/code/projects/{path_id(project_id)}/processes", params=self._sq(session))
        )

    async def start_process(
        self, project_id: str, command: str, *, name: str | None = None, session: str | None = None
    ) -> Process:
        """Start a command in the background (a dev server, a watcher): it keeps running after this returns."""
        body = {"command": command, **({"name": name} if name else {})}
        return Process.from_dict(
            await self._c._json(
                "POST", f"/api/code/projects/{path_id(project_id)}/processes", params=self._sq(session), json=body
            )
        )

    async def process_log(
        self, project_id: str, process_id: str, *, tail: int = 65536, session: str | None = None
    ) -> dict[str, Any]:
        """The end of a process's output: {"log", "truncated", "process"}. Secret values are masked."""
        params = {"tail": tail, **(self._sq(session) or {})}
        return await self._c._json(
            "GET",
            f"/api/code/projects/{path_id(project_id)}/processes/{quote(path_id(process_id), safe='')}/log",
            params=params,
        )

    async def stop_process(self, project_id: str, process_id: str, *, session: str | None = None) -> bool:
        """Stop a process and everything it started; False if it was not running."""
        d = await self._c._json(
            "POST",
            f"/api/code/projects/{path_id(project_id)}/processes/{quote(path_id(process_id), safe='')}/stop",
            params=self._sq(session),
        )
        return bool(d.get("stopped"))

    async def ports(self, project_id: str, *, session: str | None = None) -> list[Port]:
        """The TCP ports something listens on in the project's sandbox."""
        return Port.from_list(
            await self._c._json("GET", f"/api/code/projects/{path_id(project_id)}/ports", params=self._sq(session))
        )

    async def check_forward(self, project_id: str, port: int, *, session: str | None = None) -> Port:
        """May you forward this port, and does something listen on it? (Recorded in the audit log.)"""
        return Port.from_dict(
            await self._c._json(
                "POST",
                f"/api/code/projects/{path_id(project_id)}/forward",
                params=self._sq(session),
                json={"port": int(port)},
            )
        )

    def forward_url(self, project_id: str, port: int, *, session: str | None = None) -> str:
        """The WebSocket that carries one TCP connection to `port` in the sandbox (see virelo.preview)."""
        base = self._c.base_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        q = f"port={int(port)}" + (f"&session={quote(session, safe='')}" if session else "")
        return f"{base}/api/code/projects/{path_id(project_id)}/forward?{q}"
