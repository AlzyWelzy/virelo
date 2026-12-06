# SPDX-License-Identifier: AGPL-3.0-or-later
"""Responses API features that clients send and the model server does not accept.

- Namespaced tools (`{"type": "namespace", "name": ..., "tools": [...]}`, sent by Codex for groups such as its
  sub-agent tools): flattened into ordinary function tools for the model server. A call the model makes to one
  of them gets its `namespace` back in the reply, so the client can route it; when the client sends such a call
  back as input, the namespace is taken off again. A flattened name that clashes with another tool's name is
  sent as `<namespace>__<name>`.
- Hosted tools that OpenAI runs on its own servers (web search, file search, code interpreter, image
  generation, computer use, remote MCP): this server cannot run them, so they are left out of the request
  rather than failing it. A `tool_choice` that names one falls back to "auto".
"""

from __future__ import annotations

from typing import Any

HOSTED_TOOLS = frozenset(
    {
        "web_search",
        "web_search_preview",
        "web_search_preview_2025_03_11",
        "file_search",
        "code_interpreter",
        "image_generation",
        "computer_use_preview",
        "computer_use",
        "mcp",
    }
)


class Namespaces:
    """What one request's flattening did, to undo it in the reply."""

    def __init__(self) -> None:
        self.by_flat: dict[str, tuple[str, str]] = {}  # name sent upstream -> (namespace, name)
        self.by_pair: dict[tuple[str, str], str] = {}

    def __bool__(self) -> bool:
        return bool(self.by_flat)


def prepare(body: dict[str, Any]) -> Namespaces:
    """Rewrite a Responses request in place for the model server; return what to undo in the reply."""
    ns = Namespaces()
    tools = body.get("tools")
    if isinstance(tools, list):
        plain = {t.get("name") for t in tools if isinstance(t, dict) and t.get("type") != "namespace"}
        out: list[Any] = []
        dropped: set[str] = set()
        for t in tools:
            if not isinstance(t, dict):
                out.append(t)
                continue
            kind = t.get("type")
            if kind in HOSTED_TOOLS:
                dropped.add(kind)
                continue
            if kind != "namespace":
                out.append(t)
                continue
            space = str(t.get("name") or "")
            for inner in t.get("tools") or []:
                if not isinstance(inner, dict) or not inner.get("name"):
                    continue
                name = str(inner["name"])
                flat = name if name not in plain and name not in ns.by_flat else f"{space}__{name}"
                ns.by_flat[flat] = (space, name)
                ns.by_pair[(space, name)] = flat
                out.append({**inner, "name": flat})
        if out:
            body["tools"] = out
        else:
            body.pop("tools", None)
            body.pop("tool_choice", None)
            body.pop("parallel_tool_calls", None)
        choice = body.get("tool_choice")
        if isinstance(choice, dict) and choice.get("type") in dropped:
            body["tool_choice"] = "auto"
        elif isinstance(choice, dict) and choice.get("type") == "function" and choice.get("namespace"):
            pair = (str(choice["namespace"]), str(choice.get("name") or ""))
            body["tool_choice"] = {"type": "function", "name": ns.by_pair.get(pair, pair[1])}
    items = body.get("input")
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict) and it.get("type") == "function_call" and "namespace" in it:
                space = it.pop("namespace")
                if space:
                    it["name"] = ns.by_pair.get((str(space), str(it.get("name"))), it.get("name"))
    return ns


def restore_item(item: Any, ns: Namespaces) -> None:
    if isinstance(item, dict) and item.get("type") == "function_call" and item.get("name") in ns.by_flat:
        item["namespace"], item["name"] = ns.by_flat[item["name"]]


def restore_response(data: dict[str, Any], ns: Namespaces) -> dict[str, Any]:
    if ns:
        for item in data.get("output") or []:
            restore_item(item, ns)
    return data


def restore_event(obj: dict[str, Any], ns: Namespaces) -> None:
    """One streamed event: response.output_item.added/done carry the item, response.completed (and the other
    whole-response events) the output list."""
    if not ns:
        return
    restore_item(obj.get("item"), ns)
    resp = obj.get("response")
    if isinstance(resp, dict):
        restore_response(resp, ns)
