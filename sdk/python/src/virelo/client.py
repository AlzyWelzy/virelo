# SPDX-License-Identifier: AGPL-3.0-or-later
"""Synchronous client. See `virelo.aio.AsyncClient` for the asyncio version (same methods, awaited)."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import quote

import httpx

from virelo._core import (
    DEFAULT_TIMEOUT,
    DIRECT_UPLOAD_MAX,
    APIConnectionError,
    ConflictError,
    VireloError,
    backoff_seconds,
    default_headers,
    error_from_response,
    iter_sse,
    path_id,
    resolve_settings,
    should_retry,
)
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

FileInput = str | os.PathLike[str] | bytes | BinaryIO
ProgressFn = Callable[[int, int], None]


def _source(file: FileInput, name: str | None) -> tuple[Callable[[int, int], bytes], int, str]:
    """A random-access reader (offset, length) -> bytes, the total size and a file name."""
    if isinstance(file, bytes | bytearray):
        data = bytes(file)
        return (lambda off, n: data[off : off + n]), len(data), name or "upload.bin"
    if isinstance(file, str | os.PathLike):
        path = Path(file)
        size = path.stat().st_size

        def read_path(off: int, n: int) -> bytes:
            with path.open("rb") as f:
                f.seek(off)
                return f.read(n)

        return read_path, size, name or path.name
    f = file
    f.seek(0, os.SEEK_END)
    size = f.tell()

    def read_obj(off: int, n: int) -> bytes:
        f.seek(off)
        return f.read(n)

    return read_obj, size, name or Path(getattr(f, "name", "upload.bin")).name


class Client:
    """Virelo API client.

    Args:
        base_url: Your installation, e.g. "https://virelo.example.org" (default: VIRELO_BASE_URL or the
            CLI config file).
        api_key: A `vk_...` API key (default: VIRELO_API_KEY or the CLI config file).
        workspace_id: Default workspace for calls that need one (default: your first workspace).
        timeout: Request timeout (seconds or an httpx.Timeout).
        max_retries: Retries for refused (429), unavailable (502-504) and network-failed requests. Only
            requests that are safe to repeat are retried after reaching the server.
        transport: Custom httpx transport (testing, proxies).
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        workspace_id: str | None = None,
        timeout: float | httpx.Timeout = DEFAULT_TIMEOUT,
        max_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        st = resolve_settings(base_url, api_key, workspace_id)
        self.base_url = st.base_url
        self.api_key = st.api_key
        self.max_retries = max(0, max_retries)
        self._default_ws = st.workspace_id
        self._http = httpx.Client(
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

    # -------------------------------------------------------------- plumbing

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        """Send a request with retries; raise an APIError subclass for any non-2xx answer."""
        method = method.upper()
        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            try:
                r = self._http.request(method, path, **kw)
            except httpx.TransportError as e:
                if not last and should_retry(method, None, e):
                    self._sleep(backoff_seconds(attempt))
                    continue
                raise APIConnectionError(f"Could not reach {self.base_url}: {e}") from e
            if r.status_code < 400:
                return r
            if not last and should_retry(method, r.status_code, None):
                self._sleep(backoff_seconds(attempt, r.headers.get("retry-after")))
                continue
            raise error_from_response(r)
        raise AssertionError("unreachable")

    def _json(self, method: str, path: str, **kw: Any) -> Any:
        r = self.request(method, path, **kw)
        return None if r.status_code == 204 or not r.content else r.json()

    def me(self) -> Me:
        """Your account and the workspaces you belong to."""
        return Me.from_dict(self._json("GET", "/api/auth/me"))

    def workspace_id(self, workspace_id: str | Workspace | None = None) -> str:
        """Resolve the workspace to use: the argument, the client default, or your first workspace."""
        if workspace_id:
            return path_id(workspace_id)
        if not self._default_ws:
            ws = self.workspaces.list()
            if not ws:
                raise VireloError("This account has no workspace.")
            self._default_ws = ws[0].id
        return self._default_ws


class _Resource:
    def __init__(self, client: Client) -> None:
        self._c = client


class Workspaces(_Resource):
    def list(self) -> list[Workspace]:
        return Workspace.from_list(self._c._json("GET", "/api/workspaces"))

    def get(self, workspace_id: str) -> Workspace:
        return Workspace.from_dict(self._c._json("GET", f"/api/workspaces/{path_id(workspace_id)}"))

    def create(self, name: str) -> Workspace:
        return Workspace.from_dict(self._c._json("POST", "/api/workspaces", json={"name": name}))


class Conversations(_Resource):
    def list(self, workspace_id: str | None = None, *, limit: int = 100) -> list[Conversation]:
        ws = self._c.workspace_id(workspace_id)
        return Conversation.from_list(
            self._c._json("GET", f"/api/workspaces/{ws}/conversations", params={"limit": limit})
        )

    def create(self, workspace_id: str | None = None, *, title: str = "New conversation") -> Conversation:
        ws = self._c.workspace_id(workspace_id)
        return Conversation.from_dict(
            self._c._json("POST", f"/api/workspaces/{ws}/conversations", json={"title": title})
        )

    def get(self, conversation_id: str) -> ConversationDetail:
        return ConversationDetail.from_dict(self._c._json("GET", f"/api/conversations/{path_id(conversation_id)}"))

    def rename(self, conversation_id: str, title: str) -> Conversation:
        return Conversation.from_dict(
            self._c._json("PATCH", f"/api/conversations/{path_id(conversation_id)}", json={"title": title})
        )

    def delete(self, conversation_id: str) -> None:
        self._c._json("DELETE", f"/api/conversations/{path_id(conversation_id)}")


class Runs(_Resource):
    def get(self, run_id: str) -> Run:
        return Run.from_dict(self._c._json("GET", f"/api/runs/{path_id(run_id)}"))

    def cancel(self, run_id: str) -> None:
        self._c._json("POST", f"/api/runs/{path_id(run_id)}/cancel")

    def events(self, run_id: str, *, last_event_id: str | None = None, reconnects: int = 5) -> Iterator[RunEvent]:
        """Stream a run's events (Server-Sent Events) until the final `done` event.

        Reconnects after a dropped connection and resumes from the last event received.
        """
        rid, last, failures = path_id(run_id), last_event_id, 0
        while True:
            headers = {"Accept": "text/event-stream"}
            if last:
                headers["Last-Event-ID"] = last
            try:
                with self._c._http.stream(
                    "GET", f"/api/runs/{rid}/events", headers=headers, timeout=httpx.Timeout(90.0, connect=10.0)
                ) as r:
                    if r.status_code >= 400:
                        r.read()
                        raise error_from_response(r)
                    for msg in iter_sse(r.iter_lines()):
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
                self._c._sleep(backoff_seconds(failures))
                continue
            failures += 1  # stream closed without `done`: ask again (the server ends with `done`)
            if failures > reconnects:
                return

    def wait(self, run_id: str, *, timeout: float = 600, poll_interval: float = 1.0) -> Run:
        deadline = time.monotonic() + timeout
        while True:
            run = self.get(run_id)
            if run.done:
                return run
            if time.monotonic() > deadline:
                raise TimeoutError(f"Run {path_id(run_id)} is still {run.status} after {timeout:g}s")
            self._c._sleep(poll_interval)


class ChatStream:
    """Iterate to receive a turn's events; `text` accumulates the answer, `run` is final after `done`."""

    def __init__(self, client: Client, conversation_id: str, message: Message, run: Run) -> None:
        self._c = client
        self.conversation_id = conversation_id
        self.message = message
        self.run = run
        self.text = ""
        self.events: list[RunEvent] = []

    def __iter__(self) -> Iterator[RunEvent]:
        for ev in self._c.runs.events(self.run.id):
            self.events.append(ev)
            if ev.type == "text":
                self.text += ev.delta
            elif ev.type == "done" and ev.run is not None:
                self.run = ev.run
            yield ev

    def until_done(self) -> ChatStream:
        for _ in self:
            pass
        return self


class Chat(_Resource):
    def send(self, conversation_id: str, content: str) -> tuple[Message, Run]:
        """Send a message; returns your stored message and the started run (follow it with runs.events)."""
        d = self._c._json("POST", f"/api/conversations/{path_id(conversation_id)}/messages", json={"content": content})
        return Message.from_dict(d["message"]), Run.from_dict(d["run"])

    def stream(
        self,
        content: str,
        *,
        conversation_id: str | None = None,
        workspace_id: str | None = None,
        title: str | None = None,
    ) -> ChatStream:
        """Send a message (in a new conversation unless one is given) and return a live event stream."""
        if conversation_id is None:
            conv = self._c.conversations.create(workspace_id, title=title or " ".join(content.split())[:80])
            conversation_id = conv.id
        msg, run = self.send(conversation_id, content)
        return ChatStream(self._c, path_id(conversation_id), msg, run)

    def ask(self, content: str, *, conversation_id: str | None = None, workspace_id: str | None = None) -> ChatResult:
        """Send a message and wait for the complete answer."""
        s = self.stream(content, conversation_id=conversation_id, workspace_id=workspace_id).until_done()
        run = s.run if s.run.done else self._c.runs.wait(s.run.id)
        answer = s.text
        if run.status == "succeeded":
            conv = self._c.conversations.get(s.conversation_id)
            saved = [m for m in conv.messages if m.run_id == run.id and m.role == "assistant"]
            if saved:
                answer = saved[-1].content
        return ChatResult(s.conversation_id, run, answer, s.events)


class Assets(_Resource):
    def list(
        self,
        workspace_id: str | None = None,
        *,
        kind: str | None = None,
        query: str | None = None,
        limit: int = 50,
        before: str | None = None,
    ) -> list[Asset]:
        ws = self._c.workspace_id(workspace_id)
        params = {k: v for k, v in {"kind": kind, "q": query, "limit": limit, "before": before}.items() if v}
        return Asset.from_list(self._c._json("GET", f"/api/workspaces/{ws}/assets", params=params))

    def get(self, asset_id: str) -> Asset:
        return Asset.from_dict(self._c._json("GET", f"/api/assets/{path_id(asset_id)}"))

    def download(self, asset_id: str, dest: str | os.PathLike[str] | None = None) -> bytes | Path:
        """The file's bytes, or write them to `dest` (streamed) and return the path."""
        url = f"/api/assets/{path_id(asset_id)}/content"
        if dest is None:
            return self._c.request("GET", url, params={"download": "true"}).content
        path = Path(dest)
        with self._c._http.stream("GET", url, params={"download": "true"}) as r:
            if r.status_code >= 400:
                r.read()
                raise error_from_response(r)
            with path.open("wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
        return path

    def rename(self, asset_id: str, name: str) -> Asset:
        return Asset.from_dict(self._c._json("PATCH", f"/api/assets/{path_id(asset_id)}", json={"name": name}))

    def delete(self, asset_id: str) -> None:
        self._c._json("DELETE", f"/api/assets/{path_id(asset_id)}")

    def upload(
        self,
        file: FileInput,
        workspace_id: str | None = None,
        *,
        name: str | None = None,
        mime: str | None = None,
        chunked: bool | None = None,
        on_progress: ProgressFn | None = None,
    ) -> Asset:
        """Upload a file (path, bytes or binary file object).

        Files up to 64 MB go in one request; larger ones (or `chunked=True`) use the resumable chunked
        upload: parts of the server's part size, each retried on failure. `on_progress(sent, total)` is
        called after each part.
        """
        ws = self._c.workspace_id(workspace_id)
        read, size, fname = _source(file, name)
        if chunked is None:
            chunked = size > DIRECT_UPLOAD_MAX
        if not chunked:
            data = read(0, size)
            a = self._c._json(
                "POST",
                f"/api/workspaces/{ws}/assets",
                files={"file": (fname, data, mime or "application/octet-stream")},
            )
            if on_progress:
                on_progress(size, size)
            return Asset.from_dict(a)
        up = Upload.from_dict(
            self._c._json(
                "POST",
                f"/api/workspaces/{ws}/uploads",
                json={"name": fname, "size_bytes": size, "mime": mime or "application/octet-stream"},
            )
        )
        return self._send_parts(up, read, on_progress)

    def upload_status(self, upload_id: str) -> Upload:
        return Upload.from_dict(self._c._json("GET", f"/api/uploads/{path_id(upload_id)}"))

    def resume_upload(self, upload_id: str, file: FileInput, *, on_progress: ProgressFn | None = None) -> Asset:
        """Continue an interrupted chunked upload: only the parts the server is missing are sent."""
        read, _size, _ = _source(file, None)
        return self._send_parts(self.upload_status(upload_id), read, on_progress)

    def abort_upload(self, upload_id: str) -> None:
        self._c._json("DELETE", f"/api/uploads/{path_id(upload_id)}")

    def _send_parts(self, up: Upload, read: Callable[[int, int], bytes], on_progress: ProgressFn | None) -> Asset:
        def put(n: int) -> None:
            off = (n - 1) * up.part_size
            data = read(off, min(up.part_size, up.size_bytes - off))
            self._c.request(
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
            put(n)
            sent += min(up.part_size, up.size_bytes - (n - 1) * up.part_size)
            if on_progress:
                on_progress(sent, up.size_bytes)
        for _ in range(2):
            try:
                return Asset.from_dict(
                    self._c._json("POST", f"/api/uploads/{up.id}/complete", timeout=httpx.Timeout(300.0, connect=10.0))
                )
            except ConflictError as e:
                missing = (e.body or {}).get("detail", {}).get("missing") if isinstance(e.body, dict) else None
                if e.code != "parts_missing" or not missing:
                    raise
                for n in missing:
                    put(int(n))
        raise VireloError(f"Upload {up.id} could not be completed")


class Jobs(_Resource):
    def kinds(self) -> list[JobKind]:
        return JobKind.from_list(self._c._json("GET", "/api/jobs/kinds"))

    def submit(
        self, kind: str, input: dict[str, Any] | None = None, workspace_id: str | None = None, *, priority: int = 3
    ) -> Job:
        ws = self._c.workspace_id(workspace_id)
        return Job.from_dict(
            self._c._json(
                "POST", f"/api/workspaces/{ws}/jobs", json={"kind": kind, "input": input or {}, "priority": priority}
            )
        )

    def list(
        self,
        workspace_id: str | None = None,
        *,
        kind: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[Job]:
        ws = self._c.workspace_id(workspace_id)
        params = {k: v for k, v in {"kind": kind, "status": status, "limit": limit}.items() if v}
        return Job.from_list(self._c._json("GET", f"/api/workspaces/{ws}/jobs", params=params))

    def get(self, job_id: str) -> Job:
        return Job.from_dict(self._c._json("GET", f"/api/jobs/{path_id(job_id)}"))

    def cancel(self, job_id: str) -> None:
        self._c._json("POST", f"/api/jobs/{path_id(job_id)}/cancel")

    def wait(
        self,
        job_id: str,
        *,
        timeout: float = 3600,
        poll_interval: float = 2.0,
        on_update: Callable[[Job], None] | None = None,
    ) -> Job:
        """Poll until the job succeeds, fails or is cancelled. Raises TimeoutError after `timeout` seconds."""
        deadline = time.monotonic() + timeout
        while True:
            job = self.get(job_id)
            if on_update:
                on_update(job)
            if job.done:
                return job
            if time.monotonic() > deadline:
                raise TimeoutError(f"Job {path_id(job_id)} is still {job.status} after {timeout:g}s")
            self._c._sleep(poll_interval)


class Knowledge(_Resource):
    def collections(self, workspace_id: str | None = None) -> list[Collection]:
        ws = self._c.workspace_id(workspace_id)
        return Collection.from_list(self._c._json("GET", f"/api/workspaces/{ws}/knowledge"))

    def create_collection(self, name: str, workspace_id: str | None = None, *, description: str = "") -> Collection:
        ws = self._c.workspace_id(workspace_id)
        return Collection.from_dict(
            self._c._json("POST", f"/api/workspaces/{ws}/knowledge", json={"name": name, "description": description})
        )

    def delete_collection(self, collection_id: str) -> None:
        self._c._json("DELETE", f"/api/knowledge/{path_id(collection_id)}")

    def documents(self, collection_id: str) -> list[Document]:
        return Document.from_list(self._c._json("GET", f"/api/knowledge/{path_id(collection_id)}/documents"))

    def add_document(
        self,
        collection_id: str,
        *,
        asset_id: str | None = None,
        url: str | None = None,
        title: str | None = None,
    ) -> Document:
        """Index an uploaded asset or a web page. The returned document has the indexing `job_id`."""
        body = {k: v for k, v in {"asset_id": asset_id and path_id(asset_id), "url": url, "title": title}.items() if v}
        return Document.from_dict(
            self._c._json("POST", f"/api/knowledge/{path_id(collection_id)}/documents", json=body)
        )

    def get_document(self, document_id: str) -> Document:
        return Document.from_dict(self._c._json("GET", f"/api/knowledge/documents/{path_id(document_id)}"))

    def chunks(self, document_id: str, *, offset: int = 0, limit: int = 50) -> list[Chunk]:
        return Chunk.from_list(
            self._c._json(
                "GET",
                f"/api/knowledge/documents/{path_id(document_id)}/chunks",
                params={"offset": offset, "limit": limit},
            )
        )

    def reindex(self, document_id: str) -> str:
        """Re-parse and re-embed a document; returns the indexing job id."""
        return self._c._json("POST", f"/api/knowledge/documents/{path_id(document_id)}/reindex")["job_id"]

    def delete_document(self, document_id: str) -> None:
        self._c._json("DELETE", f"/api/knowledge/documents/{path_id(document_id)}")

    def search(
        self,
        query: str,
        workspace_id: str | None = None,
        *,
        collection_ids: list[str] | None = None,
        k: int = 8,
        rerank: bool = True,
    ) -> list[SearchHit]:
        ws = self._c.workspace_id(workspace_id)
        body: dict[str, Any] = {"query": query, "k": k, "rerank": rerank}
        if collection_ids:
            body["collection_ids"] = [path_id(c) for c in collection_ids]
        return SearchHit.from_list(
            self._c._json("POST", f"/api/workspaces/{ws}/knowledge/search", json=body)["results"]
        )


class Webhooks(_Resource):
    def event_types(self) -> list[EventType]:
        return EventType.from_list(self._c._json("GET", "/api/webhooks/event-types"))

    def list(self, workspace_id: str | None = None) -> list[Webhook]:
        ws = self._c.workspace_id(workspace_id)
        return Webhook.from_list(self._c._json("GET", f"/api/workspaces/{ws}/webhooks"))

    def create(
        self,
        url: str,
        events: list[str] | None = None,
        workspace_id: str | None = None,
        *,
        name: str = "",
        secret: str | None = None,
        active: bool = True,
    ) -> Webhook:
        """Create a webhook. The returned `secret` is shown only now: store it to verify signatures."""
        ws = self._c.workspace_id(workspace_id)
        body: dict[str, Any] = {"url": url, "events": events or ["*"], "name": name, "active": active}
        if secret:
            body["secret"] = secret
        return Webhook.from_dict(self._c._json("POST", f"/api/workspaces/{ws}/webhooks", json=body))

    def get(self, webhook_id: str) -> Webhook:
        return Webhook.from_dict(self._c._json("GET", f"/api/webhooks/{path_id(webhook_id)}"))

    def update(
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
        return Webhook.from_dict(self._c._json("PATCH", f"/api/webhooks/{path_id(webhook_id)}", json=body))

    def delete(self, webhook_id: str) -> None:
        self._c._json("DELETE", f"/api/webhooks/{path_id(webhook_id)}")

    def rotate_secret(self, webhook_id: str) -> Webhook:
        return Webhook.from_dict(self._c._json("POST", f"/api/webhooks/{path_id(webhook_id)}/rotate-secret"))

    def ping(self, webhook_id: str) -> WebhookDelivery:
        return WebhookDelivery.from_dict(self._c._json("POST", f"/api/webhooks/{path_id(webhook_id)}/ping"))

    def deliveries(
        self, webhook_id: str, *, status: str | None = None, event_type: str | None = None, limit: int = 50
    ) -> list[WebhookDelivery]:
        params = {k: v for k, v in {"status": status, "event_type": event_type, "limit": limit}.items() if v}
        return WebhookDelivery.from_list(
            self._c._json("GET", f"/api/webhooks/{path_id(webhook_id)}/deliveries", params=params)
        )

    def delivery(self, delivery_id: str) -> WebhookDelivery:
        return WebhookDelivery.from_dict(self._c._json("GET", f"/api/webhook-deliveries/{path_id(delivery_id)}"))

    def redeliver(self, delivery_id: str) -> WebhookDelivery:
        return WebhookDelivery.from_dict(
            self._c._json("POST", f"/api/webhook-deliveries/{path_id(delivery_id)}/redeliver")
        )


class Events(_Resource):
    def list(
        self,
        workspace_id: str | None = None,
        *,
        type: str | None = None,
        after: str | None = None,
        limit: int = 50,
    ) -> list[Event]:
        """Recent workspace events, newest first. `type` accepts an exact type or a prefix like "job.*"."""
        ws = self._c.workspace_id(workspace_id)
        params = {k: v for k, v in {"type": type, "after": after, "limit": limit}.items() if v}
        return Event.from_list(self._c._json("GET", f"/api/workspaces/{ws}/events", params=params))


class Coding(_Resource):
    """Coding projects, their sessions (each an agent with its own branch and worktree) and project variables.

    See docs/CODING_SESSIONS.md. Follow a session's turn with `runs.events(run.id)`."""

    def projects(self, workspace_id: str | None = None) -> list[CodeProject]:
        ws = self._c.workspace_id(workspace_id)
        return CodeProject.from_list(self._c._json("GET", f"/api/workspaces/{ws}/code/projects"))

    def project(self, project_id: str) -> CodeProject:
        return CodeProject.from_dict(self._c._json("GET", f"/api/code/projects/{path_id(project_id)}"))

    def sessions(
        self, project_id: str, *, status: str = "active", query: str | None = None, limit: int = 50
    ) -> list[CodeSession]:
        """The project's sessions, most recently active first. `status` is active, archived or all."""
        params = {k: v for k, v in {"status": status, "q": query, "limit": limit}.items() if v}
        return CodeSession.from_list(
            self._c._json("GET", f"/api/code/projects/{path_id(project_id)}/sessions", params=params)
        )

    def create_session(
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
        d = self._c._json("POST", f"/api/code/projects/{path_id(project_id)}/sessions", json=body)
        return CodeSession.from_dict(d["session"]), Run.from_dict(d["run"]) if d.get("run") else None

    def session(self, session_id: str) -> CodeSession:
        return CodeSession.from_dict(self._c._json("GET", f"/api/code/sessions/{path_id(session_id)}"))

    def rename_session(self, session_id: str, title: str) -> CodeSession:
        return CodeSession.from_dict(
            self._c._json("PATCH", f"/api/code/sessions/{path_id(session_id)}", json={"title": title})
        )

    def send(self, session_id: str, content: str) -> tuple[Message, Run]:
        """Give the session's agent an instruction; returns your message and the started run."""
        d = self._c._json("POST", f"/api/code/sessions/{path_id(session_id)}/messages", json={"content": content})
        return Message.from_dict(d["message"]), Run.from_dict(d["run"])

    def cancel(self, session_id: str) -> bool:
        """Stop the current turn; True if one was running."""
        return bool(self._c._json("POST", f"/api/code/sessions/{path_id(session_id)}/cancel")["stopped"])

    def pause(self, session_id: str) -> Checkpoint:
        """Stop the current turn and save a checkpoint."""
        d = self._c._json("POST", f"/api/code/sessions/{path_id(session_id)}/pause")
        return Checkpoint.from_dict(d["checkpoint"])

    def resume(self, session_id: str, content: str | None = None) -> tuple[Message, Run]:
        """Start the next turn: `content`, or "continue where you left off"."""
        d = self._c._json(
            "POST", f"/api/code/sessions/{path_id(session_id)}/resume", json={"content": content} if content else {}
        )
        return Message.from_dict(d["message"]), Run.from_dict(d["run"])

    def changes(self, session_id: str, *, patch: bool = False) -> dict[str, Any]:
        """Files changed since the session started, the commit count, a summary, conflicts with the base branch
        (None when it is gone) and, with `patch`, the diff."""
        return self._c._json(
            "GET", f"/api/code/sessions/{path_id(session_id)}/changes", params={"patch": "true" if patch else "false"}
        )

    def checkpoints(self, session_id: str) -> list[Checkpoint]:
        return Checkpoint.from_list(self._c._json("GET", f"/api/code/sessions/{path_id(session_id)}/checkpoints"))

    def checkpoint(self, session_id: str, message: str = "Checkpoint") -> Checkpoint:
        return Checkpoint.from_dict(
            self._c._json("POST", f"/api/code/sessions/{path_id(session_id)}/checkpoints", json={"message": message})
        )

    def restore(self, session_id: str, checkpoint_id: str) -> dict[str, Any]:
        """Put the files back as they were at a checkpoint. The current state is saved first (`saved_before`)."""
        return self._c._json(
            "POST",
            f"/api/code/sessions/{path_id(session_id)}/checkpoints/{quote(path_id(checkpoint_id), safe='')}/restore",
        )

    def fork(self, session_id: str, title: str | None = None) -> CodeSession:
        """A new session from this one's files as they are now, with a copy of its conversation."""
        return CodeSession.from_dict(
            self._c._json(
                "POST", f"/api/code/sessions/{path_id(session_id)}/fork", json={"title": title} if title else {}
            )
        )

    def archive(self, session_id: str) -> CodeSession:
        return CodeSession.from_dict(self._c._json("POST", f"/api/code/sessions/{path_id(session_id)}/archive"))

    def unarchive(self, session_id: str) -> CodeSession:
        return CodeSession.from_dict(self._c._json("POST", f"/api/code/sessions/{path_id(session_id)}/unarchive"))

    def delete_session(self, session_id: str, *, keep_branch: bool = False) -> None:
        """Delete the session, its worktree, checkpoints and conversation, and its branch unless `keep_branch`."""
        self._c._json(
            "DELETE",
            f"/api/code/sessions/{path_id(session_id)}",
            params={"keep_branch": "true"} if keep_branch else None,
        )

    def env(self, project_id: str) -> list[EnvVar]:
        """The project's variable names (values are never returned)."""
        return EnvVar.from_list(self._c._json("GET", f"/api/code/projects/{path_id(project_id)}/env"))

    def set_env(self, project_id: str, name: str, value: str, *, secret: bool = True) -> EnvVar:
        """Set a variable for the project's commands and terminals; `secret` values are masked in output."""
        return EnvVar.from_dict(
            self._c._json(
                "PUT",
                f"/api/code/projects/{path_id(project_id)}/env/{quote(name, safe='')}",
                json={"value": value, "secret": secret},
            )
        )

    def delete_env(self, project_id: str, name: str) -> None:
        self._c._json("DELETE", f"/api/code/projects/{path_id(project_id)}/env/{quote(name, safe='')}")

    # ---------------------------------------------------------------- coding teams (docs/CODING_TEAMS.md)

    def teams(self, project_id: str, *, limit: int = 50) -> list[Team]:
        """The project's teams, most recently changed first (with `task_counts`, without tasks)."""
        return Team.from_list(
            self._c._json("GET", f"/api/code/projects/{path_id(project_id)}/teams", params={"limit": limit})
        )

    def create_team(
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
        return Team.from_dict(self._c._json("POST", f"/api/code/projects/{path_id(project_id)}/teams", json=body))

    def team(self, team_id: str) -> Team:
        """A team with its tasks."""
        return Team.from_dict(self._c._json("GET", f"/api/code/teams/{path_id(team_id)}"))

    def set_team_tasks(self, team_id: str, tasks: list[dict[str, Any]]) -> Team:
        """Replace the plan of a team that has not started."""
        return Team.from_dict(self._c._json("PUT", f"/api/code/teams/{path_id(team_id)}/tasks", json={"tasks": tasks}))

    def start_team(self, team_id: str) -> Team:
        """Start a planned team, or carry on with one that needs attention."""
        return Team.from_dict(self._c._json("POST", f"/api/code/teams/{path_id(team_id)}/start"))

    def cancel_team(self, team_id: str) -> Team:
        """Stop the team, its agents and its unfinished tasks (branches and sessions stay)."""
        return Team.from_dict(self._c._json("POST", f"/api/code/teams/{path_id(team_id)}/cancel"))

    def rerun_team_qa(self, team_id: str) -> Team:
        """Run QA again once every task is merged."""
        return Team.from_dict(self._c._json("POST", f"/api/code/teams/{path_id(team_id)}/qa"))

    def retry_task(self, team_id: str, key: str, *, instructions: str | None = None, start: bool = True) -> Team:
        """Run a failed, blocked or cancelled task again in a new session; `instructions` are added to its own."""
        body: dict[str, Any] = {"start": start}
        if instructions:
            body["instructions"] = instructions
        return Team.from_dict(
            self._c._json("POST", f"/api/code/teams/{path_id(team_id)}/tasks/{quote(key, safe='')}/retry", json=body)
        )

    def approve_task(self, team_id: str, key: str, *, start: bool = True) -> Team:
        """Approve a failed task's changes yourself: the team merges its branch as it is."""
        return Team.from_dict(
            self._c._json(
                "POST",
                f"/api/code/teams/{path_id(team_id)}/tasks/{quote(key, safe='')}/approve",
                json={"start": start},
            )
        )

    def set_team_models(self, team_id: str, models: dict[str, str]) -> Team:
        """Choose the models of the roles of a team that is not at work ("local", "default" or a model id)."""
        path = f"/api/code/teams/{path_id(team_id)}/models"
        return Team.from_dict(self._c._json("PUT", path, json={"models": models}))

    def merge_team(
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
        return Team.from_dict(self._c._json("POST", f"/api/code/teams/{path_id(team_id)}/merge", json=body))

    def delete_team(self, team_id: str) -> None:
        """Delete a team that is not at work (its sessions and branches stay)."""
        self._c._json("DELETE", f"/api/code/teams/{path_id(team_id)}")

    def wait_team(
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
            team = self.team(team_id)
            if on_update:
                on_update(team)
            if team.stopped:
                return team
            if time.monotonic() > deadline:
                raise TimeoutError(f"Team {path_id(team_id)} is still {team.status} after {timeout:g}s")
            self._c._sleep(poll_interval)

    # ---------------------------------------------------------------- background processes and previews

    def _sq(self, session: str | None) -> dict[str, str] | None:
        return {"session": session} if session else None

    def processes(self, project_id: str, *, session: str | None = None) -> list[Process]:
        """The background processes of the project's checkout, or of a session's worktree, newest first."""
        return Process.from_list(
            self._c._json("GET", f"/api/code/projects/{path_id(project_id)}/processes", params=self._sq(session))
        )

    def start_process(
        self, project_id: str, command: str, *, name: str | None = None, session: str | None = None
    ) -> Process:
        """Start a command in the background (a dev server, a watcher): it keeps running after this returns."""
        body = {"command": command, **({"name": name} if name else {})}
        return Process.from_dict(
            self._c._json(
                "POST", f"/api/code/projects/{path_id(project_id)}/processes", params=self._sq(session), json=body
            )
        )

    def process_log(
        self, project_id: str, process_id: str, *, tail: int = 65536, session: str | None = None
    ) -> dict[str, Any]:
        """The end of a process's output: {"log", "truncated", "process"}. Secret values are masked."""
        params = {"tail": tail, **(self._sq(session) or {})}
        return self._c._json(
            "GET",
            f"/api/code/projects/{path_id(project_id)}/processes/{quote(path_id(process_id), safe='')}/log",
            params=params,
        )

    def stop_process(self, project_id: str, process_id: str, *, session: str | None = None) -> bool:
        """Stop a process and everything it started; False if it was not running."""
        d = self._c._json(
            "POST",
            f"/api/code/projects/{path_id(project_id)}/processes/{quote(path_id(process_id), safe='')}/stop",
            params=self._sq(session),
        )
        return bool(d.get("stopped"))

    def ports(self, project_id: str, *, session: str | None = None) -> list[Port]:
        """The TCP ports something listens on in the project's sandbox."""
        return Port.from_list(
            self._c._json("GET", f"/api/code/projects/{path_id(project_id)}/ports", params=self._sq(session))
        )

    def check_forward(self, project_id: str, port: int, *, session: str | None = None) -> Port:
        """May you forward this port, and does something listen on it? (Recorded in the audit log.)"""
        return Port.from_dict(
            self._c._json(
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
