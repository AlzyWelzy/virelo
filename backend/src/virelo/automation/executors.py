# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the activity-executed nodes do.

Every executor receives the run context (who the run acts for, earlier outputs, secrets) and a template
context, and returns `Executed`: the rendered input to record, the output, an optional branch and any
emails to queue. Data access uses the acting user's row-level security. Outbound HTTP to user-supplied URLs
goes through the SSRF-safe transport from agents/tools.py, which pins every connection to an address that
was checked to be public.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urljoin, urlparse

import httpcore
import httpx
from sqlalchemy import func, select

from virelo.agents.tools import _public_transport, _resolve_public, _TextExtractor
from virelo.automation import expr, graph, templating
from virelo.automation.limits import limits
from virelo.db import db_session
from virelo.db.models import (
    KnowledgeChunk,
    KnowledgeCollection,
    KnowledgeDocument,
    User,
    UserStatus,
    WorkspaceMember,
)

USER_AGENT = "VireloAutomation/0.1 (+self-hosted)"
MAX_HTTP_BYTES = 2_000_000
MAX_REDIRECTS = 5
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+\Z")


class NodeError(Exception):
    """A node failed. `retryable` errors are retried by Temporal (per the node's retries); others are final."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.retryable = retryable


@dataclass
class RunCtx:
    run_id: uuid.UUID
    workspace_id: uuid.UUID
    workspace_name: str
    automation_id: uuid.UUID
    automation_name: str
    actor_id: uuid.UUID
    actor_email: str
    actor_name: str
    trigger: str
    trigger_payload: dict[str, Any]
    started_at: str
    outputs: dict[str, Any] = field(default_factory=dict)
    statuses: dict[str, str] = field(default_factory=dict)
    secrets: dict[str, str] = field(default_factory=dict)
    # name -> allowed destination hosts ("api.example.com", "*.example.com")
    secret_hosts: dict[str, list[str]] = field(default_factory=dict)
    emails_sent: int = 0

    def secret_bag(self) -> templating.SecretBag:
        return templating.SecretBag(self.secrets)

    def template_ctx(
        self, item: Any = None, index: int | None = None, secrets: templating.SecretBag | None = None
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        return {
            "trigger": self.trigger_payload,
            "nodes": {
                k: {"output": self.outputs.get(k), "status": self.statuses.get(k, "")}
                for k in {*self.statuses, *self.outputs}
            },
            "run": {
                "id": str(self.run_id),
                "trigger": self.trigger,
                "started_at": self.started_at,
                "automation_id": str(self.automation_id),
                "automation": self.automation_name,
            },
            "workspace": {"id": str(self.workspace_id), "name": self.workspace_name},
            "me": {"email": self.actor_email, "name": self.actor_name},
            # Only HTTP request steps get a bag that can read secrets (see templating.SecretBag).
            "secrets": secrets or templating.SecretBag(allowed=False),
            "item": item,
            "index": index,
            "now": now.isoformat(timespec="seconds"),
            "today": now.date().isoformat(),
        }

    @property
    def secret_values(self) -> list[str]:
        return [v for v in self.secrets.values() if len(v) >= 4]


@dataclass
class Email:
    to: str
    subject: str
    body: str


@dataclass
class Executed:
    input: dict[str, Any]
    output: dict[str, Any]
    branch: str | None = None
    emails: list[Email] = field(default_factory=list)


def _render(v: Any, tctx: dict[str, Any]) -> Any:
    try:
        return templating.render_value(v, tctx)
    except templating.TemplateProblem as e:
        raise NodeError(str(e)) from None


# ---------------------------------------------------------------------------- triggers, logic


async def ex_condition(rc: RunCtx, node: graph.NodeIn, cfg: graph.Condition, tctx: dict) -> Executed:
    try:
        result = expr.eval_condition(cfg.expression, tctx)
    except expr.ExprError as e:
        raise NodeError(f"Condition: {e}") from None
    return Executed({"expression": cfg.expression}, {"result": result}, "true" if result else "false")


async def ex_transform(rc: RunCtx, node: graph.NodeIn, cfg: graph.Transform, tctx: dict) -> Executed:
    text = _render(cfg.template, tctx)
    if cfg.output == "json":
        try:
            value = json.loads(text)
        except ValueError as e:
            raise NodeError(f"The template did not produce valid JSON: {e}") from None
        return Executed({"template": cfg.template}, {"value": value, "text": text})
    return Executed({"template": cfg.template}, {"text": text})


# ---------------------------------------------------------------------------- web


def _searxng():
    from virelo.research.client import SearxngClient

    return SearxngClient()


async def ex_web_search(rc: RunCtx, node: graph.NodeIn, cfg: graph.WebSearch, tctx: dict) -> Executed:
    from virelo.research.client import SearchError

    query = " ".join(str(_render(cfg.query, tctx)).split())[:400]
    if not query:
        raise NodeError("The search query is empty.")
    try:
        res = await _searxng().search(query, max_results=cfg.max_results, time_range=cfg.time_range)
    except SearchError as e:
        raise NodeError(f"Web search failed: {e}", retryable=True) from None
    results = [
        {"title": r.title, "url": r.url, "snippet": r.snippet, "published": r.published} for r in res.results
    ]
    lines = [f"{i}. {r['title']}\n   {r['url']}\n   {r['snippet']}" for i, r in enumerate(results, 1)]
    return Executed(
        {"query": query, "max_results": cfg.max_results, "time_range": cfg.time_range},
        {"query": query, "results": results, "count": len(results), "text": "\n".join(lines)},
    )


@dataclass
class HttpResult:
    status: int
    url: str
    headers: dict[str, str]
    body: bytes
    content_type: str


def host_allowed(host: str, patterns: list[str]) -> bool:
    """Whether `host` matches one of the patterns: an exact host name or `*.domain` (subdomains only)."""
    h = host.lower().rstrip(".")
    for p in patterns:
        p = p.lower().strip().rstrip(".")
        if p.startswith("*."):
            if h.endswith(p[1:]) and len(h) > len(p) - 1:
                return True
        elif p and h == p:
            return True
    return False


def _origin(url: str) -> tuple[str, str, int | None]:
    p = urlparse(url)
    return (p.scheme, (p.hostname or "").lower(), p.port)


def _check_url(url: str) -> str:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise NodeError("Only absolute http:// or https:// URLs are allowed.")
    if p.username or p.password:
        raise NodeError("Credentials in URLs are not allowed; use a header with a secret instead.")
    return url


async def safe_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
    timeout: float = 30.0,
    follow: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
    lan: bool = False,
) -> HttpResult:
    """One HTTP exchange with a public address. Redirects (GET/HEAD only) are re-checked hop by hop, and the
    caller's headers (which may carry secrets) are dropped as soon as a redirect leaves the original origin.

    `lan`: the outbound-URL rule of security/outbound.py instead (HTTP request steps): https:// for public
    hosts, http:// or https:// to hosts on the local network, internal addresses never."""
    from virelo.security.outbound import OutboundUnresolvable, check_outbound_url, outbound_transport

    current = _check_url(url)
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
            trust_env=False,
            transport=transport or (outbound_transport() if lan else _public_transport()),
            headers={"User-Agent": USER_AGENT},
        ) as c:
            for _ in range(MAX_REDIRECTS + 1):
                if transport is None:
                    # Early, friendly refusal; the transport enforces it again at connect time.
                    if lan:
                        await check_outbound_url(current, max_length=10_000)
                    else:
                        await _resolve_public(urlparse(current).hostname or "")
                async with c.stream(method, current, headers=headers, content=content) as r:
                    if follow and method in ("GET", "HEAD") and r.is_redirect and r.headers.get("location"):
                        nxt = _check_url(urljoin(current, r.headers["location"]))
                        if _origin(nxt) != _origin(current):
                            headers = None
                        current = nxt
                        continue
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_HTTP_BYTES:
                            raise NodeError(f"The response is larger than {MAX_HTTP_BYTES // 1_000_000} MB.")
                    hdrs = {k.lower(): v for k, v in r.headers.items() if k.lower() != "set-cookie"}
                    return HttpResult(
                        r.status_code,
                        current,
                        dict(list(hdrs.items())[:40]),
                        bytes(body),
                        r.headers.get("content-type", ""),
                    )
            raise NodeError("Too many redirects.")
    except NodeError:
        raise
    except httpx.InvalidURL as e:
        raise NodeError(f"Invalid URL: {e}") from None
    except OutboundUnresolvable as e:
        raise NodeError(str(e), retryable=True) from None
    except ValueError as e:  # refused address
        raise NodeError(f"Refused: {e}") from None
    except (httpx.TimeoutException, httpcore.TimeoutException):
        raise NodeError(f"Timed out talking to {urlparse(current).hostname}.", retryable=True) from None
    except (httpx.HTTPError, httpcore.ConnectError, OSError) as e:
        raise NodeError(
            f"Could not reach {urlparse(current).hostname}: {type(e).__name__}", retryable=True
        ) from None


def _decode(res: HttpResult) -> str:
    m = re.search(r"charset=([\w-]+)", res.content_type)
    try:
        return res.body.decode(m.group(1) if m else "utf-8", errors="replace")
    except LookupError:
        return res.body.decode("utf-8", errors="replace")


async def ex_fetch_url(
    rc: RunCtx, node: graph.NodeIn, cfg: graph.FetchUrl, tctx: dict, *, transport=None
) -> Executed:
    url = str(_render(cfg.url, tctx)).strip()
    res = await safe_request("GET", url, timeout=float(graph.timeout_s(node)), transport=transport)
    if res.status >= 400:
        raise NodeError(f"{res.url} returned HTTP {res.status}.", retryable=res.status >= 500)
    ctype = res.content_type
    if not any(t in ctype for t in ("text/", "json", "xml", "javascript")) and ctype:
        raise NodeError(f"{res.url} returned {ctype}, which is not text.")
    text, title = _decode(res), ""
    if "html" in ctype:
        ex = _TextExtractor()
        ex.feed(text)
        title, text = ex.title.strip(), ex.text()
    return Executed({"url": url}, {"url": res.url, "status": res.status, "title": title, "text": text})


def _without_path(url: str) -> str:
    """A URL that contained a secret, as run history shows it: scheme and host only."""
    p = urlparse(url)
    return f"{p.scheme}://{p.hostname or ''}{f':{p.port}' if p.port else ''}/{templating.REDACTED}"


async def ex_http_request(
    rc: RunCtx, node: graph.NodeIn, cfg: graph.HttpRequest, tctx: dict, *, transport=None
) -> Executed:
    # Secrets are readable here only, and every one the templates read must allow the destination host.
    bag = rc.secret_bag()
    tctx = {**tctx, "secrets": bag}

    def render_field(v: Any) -> tuple[str, bool]:
        """The rendered field, and whether it read a secret. Such fields are never recorded: redaction only
        finds a secret's exact value, not `secrets.X|urlencode`, a slice or a reversed copy of it. An error
        while rendering one is not shown either (its message can contain the secret)."""
        before = bag.reads
        try:
            out = str(_render(v, tctx))
        except NodeError:
            if bag.reads != before:
                raise NodeError("A template that reads a secret failed (details hidden).") from None
            raise
        return out, bag.reads != before

    url, url_secret = render_field(cfg.url)
    url = url.strip()
    headers: dict[str, str] = {}
    secret_headers: set[str] = set()
    for k, v in cfg.headers.items():
        headers[k], used = render_field(v)
        if used:
            secret_headers.add(k)
    for k, v in headers.items():
        if "\r" in v or "\n" in v:
            raise NodeError(f"Header {k} contains a line break.")
    content: bytes | None = None
    body_secret = False
    if cfg.method not in ("GET", "HEAD") and cfg.body:
        body, body_secret = render_field(cfg.body)
        if cfg.body_type == "json":
            try:
                json.loads(body)
            except ValueError as e:
                raise NodeError(f"The body is not valid JSON: {e}") from None
            headers.setdefault("Content-Type", "application/json")
        else:
            headers.setdefault("Content-Type", "text/plain; charset=utf-8")
        content = body.encode()
    if bag.used:
        _check_url(url)
        p = urlparse(url)
        if p.scheme != "https":
            raise NodeError("Secrets are only sent over https://.")
        for name in sorted(bag.used):
            hosts = rc.secret_hosts.get(name) or []
            if not host_allowed(p.hostname or "", hosts):
                raise NodeError(
                    f"The secret {name} may only be sent to {', '.join(hosts) or 'no host'}, "
                    f"not to {p.hostname}."
                )
    try:
        res = await safe_request(
            cfg.method,
            url,
            headers=headers,
            content=content,
            timeout=float(graph.timeout_s(node)),
            follow=cfg.method in ("GET", "HEAD"),
            transport=transport,
            lan=True,
        )
    except NodeError as e:
        if url_secret and str(e).startswith("Invalid URL"):  # httpx quotes the URL
            raise NodeError("Invalid URL (not shown: it contains a secret).") from None
        raise
    text = _decode(res)
    shown_url = _without_path(url) if url_secret else url
    final_url = _without_path(res.url) if url_secret else res.url
    out: dict[str, Any] = {"status": res.status, "url": final_url, "headers": res.headers, "body": text}
    if "json" in res.content_type:
        try:
            out["json"] = json.loads(text)
        except ValueError:
            pass
    recorded = {
        "method": cfg.method,
        "url": shown_url,
        "headers": {k: (templating.REDACTED if k in secret_headers else v) for k, v in headers.items()},
        "body": templating.REDACTED if body_secret else (content or b"").decode()[:20_000],
        "secrets_used": sorted(bag.used),
    }
    if cfg.fail_on_status and res.status >= 400:
        raise NodeError(f"{cfg.method} {final_url} returned HTTP {res.status}.", retryable=res.status >= 500)
    return Executed(recorded, out)


# ---------------------------------------------------------------------------- knowledge


async def ex_knowledge(rc: RunCtx, node: graph.NodeIn, cfg: graph.KnowledgeSearch, tctx: dict) -> Executed:
    from virelo.knowledge.search import search

    collection = str(_render(cfg.collection, tctx)).strip()
    async with db_session(rc.actor_id) as s:
        cols = None
        if collection:
            cols = list(
                await s.scalars(
                    select(KnowledgeCollection.id).where(
                        KnowledgeCollection.workspace_id == rc.workspace_id,
                        KnowledgeCollection.name.ilike(collection),
                    )
                )
            )
            if not cols:
                raise NodeError(f"No knowledge collection named {collection!r} in this workspace.")
        if cfg.mode == "recent":
            since = datetime.now(UTC) - timedelta(hours=cfg.since_hours)
            q = select(KnowledgeDocument).where(
                KnowledgeDocument.workspace_id == rc.workspace_id,
                KnowledgeDocument.status == "ready",
                KnowledgeDocument.created_at >= since,
            )
            if cols:
                q = q.where(KnowledgeDocument.collection_id.in_(cols))
            docs = (await s.scalars(q.order_by(KnowledgeDocument.created_at.desc()).limit(cfg.k))).all()
            results = []
            for d in docs:
                chunks = (
                    await s.scalars(
                        select(KnowledgeChunk.text)
                        .where(KnowledgeChunk.document_id == d.id)
                        .order_by(KnowledgeChunk.seq)
                        .limit(4)
                    )
                ).all()
                excerpt = "\n\n".join(chunks)[:4000]
                results.append(
                    {
                        "document_id": str(d.id),
                        "title": d.title,
                        "source_url": d.source_url,
                        "created_at": d.created_at.isoformat() if d.created_at else None,
                        "excerpt": excerpt,
                    }
                )
            text = "\n\n---\n\n".join(f"## {r['title']}\n{r['excerpt']}" for r in results)
            return Executed(
                {"mode": "recent", "since_hours": cfg.since_hours, "collection": collection},
                {"results": results, "count": len(results), "text": text},
            )
        query = str(_render(cfg.query, tctx)).strip()[:2000]
        if not query:
            raise NodeError("The search query is empty.")
        try:
            hits = await search(s, rc.workspace_id, query, collection_ids=cols, k=cfg.k)
        except httpx.HTTPError:
            raise NodeError("The knowledge search service is unavailable.", retryable=True) from None
    results = [
        {
            "document_id": h.document_id,
            "title": h.document_title,
            "citation": h.citation(),
            "text": h.text,
            "score": h.score,
            "source_url": h.source_url,
        }
        for h in hits
    ]
    text = "\n\n---\n\n".join(f"[{i}] {r['citation']}\n{r['text']}" for i, r in enumerate(results, 1))
    return Executed(
        {"mode": "search", "query": query, "collection": collection, "k": cfg.k},
        {"query": query, "results": results, "count": len(results), "text": text},
    )


# ---------------------------------------------------------------------------- people


async def workspace_member_emails(workspace_id: uuid.UUID, actor_id: uuid.UUID) -> dict[str, str]:
    """lower(email) -> email of active members, read with the actor's row-level security."""
    async with db_session(actor_id) as s:
        rows = (
            await s.execute(
                select(User.email)
                .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
                .where(WorkspaceMember.workspace_id == workspace_id, User.status == UserStatus.active)
            )
        ).all()
    return {r[0].lower(): r[0] for r in rows}


async def workspace_writer_emails(workspace_id: uuid.UUID, actor_id: uuid.UUID) -> list[str]:
    async with db_session(actor_id) as s:
        rows = (
            await s.execute(
                select(User.email)
                .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
                .where(
                    WorkspaceMember.workspace_id == workspace_id,
                    User.status == UserStatus.active,
                    WorkspaceMember.role.in_(["owner", "admin", "member"]),
                )
                .order_by(func.lower(User.email))
            )
        ).all()
    return [r[0] for r in rows]


async def resolve_recipients(rc: RunCtx, entries: list[str]) -> list[str]:
    members = await workspace_member_emails(rc.workspace_id, rc.actor_id)
    out: list[str] = []
    for entry in entries:
        for raw in re.split(r"[,;\s]+", entry.strip()):
            if not raw:
                continue
            addr = rc.actor_email if raw.lower() == "me" else raw
            if not EMAIL_RE.match(addr):
                raise NodeError(f"{raw!r} is not an email address.")
            real = members.get(addr.lower())
            if real is None:
                raise NodeError(f"{addr} is not a member of this workspace; automations only email members.")
            if real not in out:
                out.append(real)
    if not out:
        raise NodeError("No recipients.")
    if len(out) > 10:
        raise NodeError("At most 10 recipients per message.")
    return out


def _footer(rc: RunCtx) -> str:
    return (
        f"\n\n--\nSent by the automation “{rc.automation_name}” in the Virelo workspace "
        f"“{rc.workspace_name}” (run {rc.run_id})."
    )


def _budget_emails(rc: RunCtx, n: int) -> None:
    cap = limits().max_emails_per_run
    if rc.emails_sent + n > cap:
        raise NodeError(f"This run would send more than {cap} emails.")
    rc.emails_sent += n


async def ex_email(rc: RunCtx, node: graph.NodeIn, cfg: graph.EmailSend, tctx: dict) -> Executed:
    to = [str(x) for x in _render(cfg.to, tctx)]
    recipients = await resolve_recipients(rc, to)
    subject = " ".join(str(_render(cfg.subject, tctx)).split())[:300] or "(no subject)"
    body = str(_render(cfg.body, tctx))[:100_000]
    _budget_emails(rc, len(recipients))
    emails = [Email(r, subject, body + _footer(rc)) for r in recipients]
    return Executed(
        {"to": recipients, "subject": subject, "body": body},
        {"sent_to": recipients, "subject": subject},
        emails=emails,
    )


async def ex_notify(rc: RunCtx, node: graph.NodeIn, cfg: graph.Notify, tctx: dict) -> Executed:
    # Virelo has no in-app notification centre yet, so notifications are delivered by email.
    to = [str(x) for x in _render(cfg.to, tctx)]
    recipients = await resolve_recipients(rc, to)
    title = " ".join(str(_render(cfg.title, tctx)).split())[:300]
    message = str(_render(cfg.message, tctx))[:50_000]
    _budget_emails(rc, len(recipients))
    emails = [Email(r, title, (message or title) + _footer(rc)) for r in recipients]
    return Executed(
        {"to": recipients, "title": title, "message": message},
        {"notified": recipients, "channel": "email", "title": title},
        emails=emails,
    )


EXECUTORS = {
    "condition": ex_condition,
    "transform": ex_transform,
    "tool.web_search": ex_web_search,
    "tool.fetch_url": ex_fetch_url,
    "http.request": ex_http_request,
    "knowledge.search": ex_knowledge,
    "email.send": ex_email,
    "notify": ex_notify,
}


# ---------------------------------------------------------------------------- loops


def loop_items(rc: RunCtx, node: graph.NodeIn, tctx: dict, budget: int) -> list[Any] | None:
    """Items of a node's `for_each`, or None if it does not loop. Bounded by the loop and run limits."""
    if not node.for_each.strip():
        return None
    try:
        items = expr.evaluate(expr.parse(node.for_each), tctx)
    except expr.ExprError as e:
        raise NodeError(f"for each: {e}") from None
    if items is None:
        items = []
    if isinstance(items, dict):
        items = [{"key": k, "value": v} for k, v in items.items()]
    if not isinstance(items, list):
        raise NodeError("for each must produce a list.")
    cap = limits().max_loop_items
    if len(items) > cap:
        raise NodeError(f"for each produced {len(items)} items; the limit is {cap}.")
    if len(items) > budget:
        raise NodeError("This run has used up its step budget.")
    return items


def merge_loop_outputs(outputs: list[dict[str, Any]]) -> dict[str, Any]:
    texts = [str(o["text"]) for o in outputs if isinstance(o, dict) and "text" in o]
    merged: dict[str, Any] = {"items": outputs, "count": len(outputs)}
    if texts:
        merged["text"] = "\n\n".join(texts)
    return merged
