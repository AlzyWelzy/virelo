# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading usage, time to first token and tool calls out of responses and server-sent event streams, for the
three protocols, without changing what the client receives (except the model name: clients see the alias).

Pure functions and a small SSE splitter, so they are unit-tested on recorded streams.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

# Stream event types that carry generated output, per protocol (time to first token = the first of these).
_RESPONSES_OUTPUT = (
    "response.output_text.delta",
    "response.reasoning_text.delta",
    "response.reasoning_summary_text.delta",
    "response.function_call_arguments.delta",
    "response.refusal.delta",
)


@dataclass
class Meter:
    protocol: str
    alias: str
    served: str
    start: float = field(default_factory=time.monotonic)
    first_output_at: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    tool_calls: int = 0
    response_ids: list[str] = field(default_factory=list)
    finish: str = ""

    def output_seen(self) -> None:
        if self.first_output_at is None:
            self.first_output_at = time.monotonic()

    @property
    def ttft_ms(self) -> int | None:
        return None if self.first_output_at is None else int((self.first_output_at - self.start) * 1000)

    @property
    def total_tokens(self) -> int:
        return (self.prompt_tokens or 0) + (self.completion_tokens or 0)


def rename_model(obj: Any, served: str, alias: str) -> None:
    """Replace the upstream's model name with the alias the client asked for, wherever a protocol puts it."""
    if not isinstance(obj, dict):
        return
    if obj.get("model") == served or (
        isinstance(obj.get("model"), str) and obj["model"].startswith("/models/")
    ):
        obj["model"] = alias
    for k in ("response", "message"):
        inner = obj.get(k)
        if isinstance(inner, dict) and (
            inner.get("model") == served or str(inner.get("model", "")).startswith("/models/")
        ):
            inner["model"] = alias


def observe_json(m: Meter, obj: dict[str, Any]) -> None:
    """A complete (non-streamed) response."""
    u = obj.get("usage") or {}
    if m.protocol in ("openai_chat", "openai_completions", "embeddings", "fim"):
        m.prompt_tokens = u.get("prompt_tokens")
        m.completion_tokens = u.get("completion_tokens")
        for c in obj.get("choices") or []:
            m.tool_calls += len(((c.get("message") or {}).get("tool_calls")) or [])
            m.finish = c.get("finish_reason") or m.finish
    elif m.protocol == "openai_responses":
        m.prompt_tokens = u.get("input_tokens")
        m.completion_tokens = u.get("output_tokens")
        m.tool_calls += sum(1 for it in obj.get("output") or [] if it.get("type") == "function_call")
        if obj.get("id"):
            m.response_ids.append(obj["id"])
        m.finish = obj.get("status") or ""
    elif m.protocol == "anthropic":
        m.prompt_tokens = u.get("input_tokens")
        m.completion_tokens = u.get("output_tokens")
        m.tool_calls += sum(1 for b in obj.get("content") or [] if b.get("type") == "tool_use")
        m.finish = obj.get("stop_reason") or ""


def observe_event(m: Meter, event: str | None, obj: dict[str, Any]) -> bool:
    """One streamed event. Returns False when the event must not be forwarded (a usage-only chat chunk the
    gateway asked for on its own account)."""
    if m.protocol in ("openai_chat", "openai_completions", "fim"):
        for c in obj.get("choices") or []:
            d = c.get("delta") or {}
            if (
                d.get("content")
                or d.get("reasoning_content")
                or d.get("reasoning")
                or d.get("tool_calls")
                or c.get("text")
            ):
                m.output_seen()
            m.tool_calls += sum(1 for t in d.get("tool_calls") or [] if t.get("id"))
            if c.get("finish_reason"):
                m.finish = c["finish_reason"]
        u = obj.get("usage")
        if u:
            m.prompt_tokens = u.get("prompt_tokens")
            m.completion_tokens = u.get("completion_tokens")
            if not obj.get("choices"):
                return obj.pop("_virelo_keep", False)
        return True
    typ = obj.get("type") or event or ""
    if m.protocol == "openai_responses":
        if typ in _RESPONSES_OUTPUT:
            m.output_seen()
        elif typ == "response.output_item.added" and (obj.get("item") or {}).get("type") == "function_call":
            m.tool_calls += 1
        elif typ in ("response.created", "response.completed", "response.incomplete", "response.failed"):
            r = obj.get("response") or {}
            if r.get("id") and r["id"] not in m.response_ids:
                m.response_ids.append(r["id"])
            if typ != "response.created":
                u = r.get("usage") or {}
                m.prompt_tokens = u.get("input_tokens", m.prompt_tokens)
                m.completion_tokens = u.get("output_tokens", m.completion_tokens)
                m.finish = r.get("status") or typ
    elif m.protocol == "anthropic":
        if typ == "message_start":
            u = (obj.get("message") or {}).get("usage") or {}
            m.prompt_tokens = u.get("input_tokens")
        elif typ == "content_block_start":
            if (obj.get("content_block") or {}).get("type") == "tool_use":
                m.tool_calls += 1
                m.output_seen()
        elif typ == "content_block_delta":
            m.output_seen()
        elif typ == "message_delta":
            u = obj.get("usage") or {}
            if u.get("output_tokens") is not None:
                m.completion_tokens = u["output_tokens"]
            if u.get("input_tokens"):
                m.prompt_tokens = u["input_tokens"]
            m.finish = (obj.get("delta") or {}).get("stop_reason") or m.finish
    return True


class SSESplitter:
    """Splits a byte stream into complete server-sent events (separated by a blank line)."""

    def __init__(self) -> None:
        self.buf = b""

    def feed(self, chunk: bytes) -> list[bytes]:
        self.buf += chunk.replace(b"\r\n", b"\n")
        out = []
        while True:
            i = self.buf.find(b"\n\n")
            if i < 0:
                break
            out.append(self.buf[:i])
            self.buf = self.buf[i + 2 :]
        return out

    def rest(self) -> bytes:
        b, self.buf = self.buf, b""
        return b


def process_event(
    m: Meter, raw: bytes, *, keep_usage_chunk: bool, rewrite: Callable[[dict[str, Any]], None] | None = None
) -> bytes | None:
    """Observe one raw event and return the bytes to forward (with a trailing blank line), or None to drop it.
    rewrite(obj) may change a JSON event in place before it is forwarded."""
    event = None
    data_lines: list[bytes] = []
    other: list[bytes] = []
    for line in raw.split(b"\n"):
        if line.startswith(b"data:"):
            data_lines.append(line[5:].lstrip(b" "))
        elif line.startswith(b"event:"):
            event = line[6:].strip().decode("utf-8", "replace")
            other.append(line)
        elif line:
            other.append(line)
    if not data_lines:
        return raw + b"\n\n"
    data = b"\n".join(data_lines)
    if data.strip() == b"[DONE]":
        return raw + b"\n\n"
    try:
        obj = json.loads(data)
    except ValueError:
        return raw + b"\n\n"
    if not isinstance(obj, dict):
        return raw + b"\n\n"
    if keep_usage_chunk:
        obj["_virelo_keep"] = True
    forward = observe_event(m, event, obj)
    obj.pop("_virelo_keep", None)
    if not forward:
        return None
    rename_model(obj, m.served, m.alias)
    if rewrite is not None:
        rewrite(obj)
    head = b"\n".join(other)
    body = b"data: " + json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
    return (head + b"\n" + body if head else body) + b"\n\n"
