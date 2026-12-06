# SPDX-License-Identifier: AGPL-3.0-or-later
"""Model aliases: the stable names clients use, what serves them, and what each one can do.

Aliases live in the `model_aliases` table (administrators repoint them in the admin console). Availability is
checked by asking each upstream which models it serves, at most every AVAILABILITY_S seconds. Capabilities
come from the compatibility lab (`capabilities` in the alias's model registry entry, `ai_models.benchmark`
-> "gateway"); a capability the lab has not confirmed is reported as unknown, never as supported.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import select

from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import AIModel
from virelo.db.models_gateway import ModelAlias

log = logging.getLogger("virelo.gateway")

ALIASES_S = 10.0
AVAILABILITY_S = 15.0

# Which registry task an upstream serves, to find the default model's metadata when an alias names none.
UPSTREAM_TASK = {"llm": "chat", "coder": "code_completion", "embed": "embedding", "rerank": "rerank"}


def upstream_url(upstream: str) -> str:
    """Base URL of an upstream, without a trailing slash. OpenAI-style servers include /v1."""
    s = get_settings()
    return {
        "llm": s.llm_base_url,
        "coder": s.coder_base_url,
        "embed": s.embed_base_url,
        "rerank": s.rerank_base_url,
    }[upstream].rstrip("/")


@dataclass
class Alias:
    alias: str
    upstream: str
    served_model: str
    description: str = ""
    defaults: dict[str, Any] = field(default_factory=dict)
    sort: int = 100
    model: dict[str, Any] = field(default_factory=dict)  # registry metadata (repo, licence, sizes)
    capabilities: dict[str, Any] = field(default_factory=dict)
    context_length: int | None = None
    available: bool = False
    served_root: str | None = None  # the model directory or repository the upstream serves (vLLM's `root`)


_aliases: tuple[float, dict[str, Alias]] = (0.0, {})
_served: dict[str, tuple[float, dict[str, dict[str, Any]] | None]] = {}
_lock = asyncio.Lock()


def _model_meta(m: AIModel | None) -> dict[str, Any]:
    if m is None:
        return {}
    return {
        "id": m.id,
        "repo": m.repo,
        "revision": m.revision,
        "license": m.license,
        "commercial_use": m.commercial_use,
        "task": m.task,
        "backend": m.backend,
        "size_gb": m.size_gb,
        "vram_gb": m.vram_gb,
        "gpu": m.gpu,
        "status": m.status,
    }


async def _load_aliases() -> dict[str, Alias]:
    async with db_session(is_admin=True) as s:
        rows = (await s.scalars(select(ModelAlias).where(ModelAlias.enabled.is_(True)))).all()
        models = {m.id: m for m in (await s.scalars(select(AIModel))).all()}
    defaults = {}
    for m in models.values():
        if m.default_for_task and m.status == "installed":
            defaults.setdefault(m.task, m)
    out: dict[str, Alias] = {}
    for r in rows:
        m = models.get(r.model_id) if r.model_id else defaults.get(UPSTREAM_TASK.get(r.upstream, ""))
        caps = dict(((m.benchmark or {}).get("gateway") or {}).get("capabilities") or {}) if m else {}
        out[r.alias] = Alias(
            alias=r.alias,
            upstream=r.upstream,
            served_model=r.served_model,
            description=r.description,
            defaults=dict(r.defaults or {}),
            sort=r.sort,
            model=_model_meta(m),
            capabilities=caps,
        )
    return out


async def _served_models(upstream: str) -> dict[str, dict[str, Any]] | None:
    """Models an upstream serves right now ({name: info}), or None when it does not answer."""
    hit = _served.get(upstream)
    now = time.monotonic()
    if hit and now - hit[0] < AVAILABILITY_S:
        return hit[1]
    base = upstream_url(upstream)
    result: dict[str, dict[str, Any]] | None
    try:
        async with httpx.AsyncClient(timeout=3) as c:
            if upstream in ("llm", "coder"):
                r = await c.get(base + "/models")
                r.raise_for_status()
                result = {
                    m["id"]: {
                        "context_length": m.get("max_model_len") or (m.get("meta") or {}).get("n_ctx_train"),
                        "root": m.get("root"),
                    }
                    for m in r.json().get("data", [])
                }
            else:  # text-embeddings-inference: /info names the model it serves
                r = await c.get(base + "/info")
                r.raise_for_status()
                info = r.json()
                result = {
                    "*": {"context_length": info.get("max_input_length"), "model_id": info.get("model_id")}
                }
    except (httpx.HTTPError, ValueError, KeyError):
        result = None
    _served[upstream] = (now, result)
    return result


async def all_aliases() -> dict[str, Alias]:
    global _aliases
    now = time.monotonic()
    if now - _aliases[0] >= ALIASES_S:
        async with _lock:
            if time.monotonic() - _aliases[0] >= ALIASES_S:
                try:
                    _aliases = (time.monotonic(), await _load_aliases())
                except Exception:  # keep serving the last good copy if the database blips
                    log.exception("loading model aliases failed")
                    if not _aliases[1]:
                        raise
    aliases = _aliases[1]
    for a in aliases.values():
        served = await _served_models(a.upstream)
        info = None if served is None else (served.get(a.served_model) or served.get("*"))
        a.available = info is not None
        if info:
            a.context_length = info.get("context_length")
            a.served_root = info.get("root") or info.get("model_id")
    return aliases


async def resolve(name: str) -> Alias | None:
    return (await all_aliases()).get(name)


def forget() -> None:
    global _aliases
    _aliases = (0.0, {})
    _served.clear()
