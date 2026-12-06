# SPDX-License-Identifier: AGPL-3.0-or-later
"""What serves each model, how it performs in practice, and whether the inference services are up.

Used by the admin console (Models and Capacity pages). Everything here reads the installation's own internal
services (fixed URLs from the configuration, never user input) and its own usage records. Nothing leaves the
server.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Any

import httpx

from virelo.config import get_settings
from virelo.inference.catalog import CATALOG
from virelo.jobs.base import KINDS

# Tests replace this with an httpx.MockTransport.
TRANSPORT: httpx.AsyncBaseTransport | None = None

# Which service runs a model of each task, and which job kinds use it. Chat and reranking are called directly
# (chat runs, knowledge search), not through jobs.
TASK_RUNTIME: dict[str, dict[str, Any]] = {
    "chat": {"service": "llm", "kinds": []},
    "embedding": {"service": "embed", "kinds": ["knowledge.ingest"]},
    "rerank": {"service": "rerank", "kinds": []},
    "code_completion": {"service": "coder", "kinds": []},  # optional (install.sh --autocomplete)
    "image": {"service": "comfyui", "kinds": ["image.generate"]},
    "image-edit": {"service": "comfyui", "kinds": ["image.edit"]},
    "upscale": {"service": "comfyui", "kinds": ["image.upscale"]},
    "video": {"service": "comfyui", "kinds": ["video.generate"]},
    "tts": {"service": "speech", "kinds": ["speech.tts"]},
    "asr": {"service": "speech", "kinds": ["speech.transcribe"]},
}

# Services that only exist on installations with a GPU (compose profile `gpu`).
GPU_ONLY_SERVICES = frozenset({"comfyui", "speech"})


def runtime_for(task: str) -> dict[str, Any]:
    """Service, job kinds and the queues those kinds run on, for a model task."""
    rt = TASK_RUNTIME.get(task, {"service": "", "kinds": []})
    kinds = [k for k in rt["kinds"] if k in KINDS]
    queues = sorted({KINDS[k].queue for k in kinds})
    return {"service": rt["service"], "kinds": kinds, "queues": queues}


def model_keys(entry: dict[str, Any]) -> set[str]:
    """Names under which usage records can refer to a catalog model: its id, its repository, and the file names
    ComfyUI loads (media jobs record the weight files a workflow used)."""
    keys = {str(entry["id"]).lower(), str(entry.get("repo", "")).lower()}
    for _folder, rel in entry.get("comfy_links") or []:
        keys.add(PurePosixPath(rel).name.lower())
    keys.discard("")
    return keys


def _pieces(model_field: str) -> set[str]:
    out = set()
    for p in model_field.split(","):
        p = p.strip().lower()
        if p:
            out.add(p)
            out.add(PurePosixPath(p).name)
    return out


def attribute_usage(
    rows: Iterable[tuple[str, str, str, int, float, float]], catalog: list[dict[str, Any]] | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Attribute usage aggregates to catalog models.

    `rows` are (model field, usage kind, unit, events, quantity, gpu_seconds). A media job that used several
    weight files (a diffusion model, a text encoder, a LoRA) counts for every catalog model among them.
    Pure function (unit-tested).
    """
    entries = [(e["id"], model_keys(e)) for e in (catalog if catalog is not None else CATALOG)]
    out: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    for model_field, kind, unit, events, qty, gpu in rows:
        pieces = _pieces(model_field or "")
        if not pieces:
            continue
        for model_id, keys in entries:
            if not (pieces & keys):
                continue
            agg = out.setdefault(model_id, {}).setdefault(
                (kind, unit), {"kind": kind, "unit": unit, "events": 0, "quantity": 0.0, "gpu_seconds": 0.0}
            )
            agg["events"] += int(events or 0)
            agg["quantity"] += float(qty or 0)
            agg["gpu_seconds"] += float(gpu or 0)
    result: dict[str, list[dict[str, Any]]] = {}
    for model_id, by_kind in out.items():
        items = []
        for agg in by_kind.values():
            q, g = agg["quantity"], agg["gpu_seconds"]
            items.append(
                {
                    **agg,
                    "quantity": round(q, 3),
                    "gpu_seconds": round(g, 3),
                    # GPU time per unit produced (per image, per second of audio or video), when both are known.
                    "gpu_seconds_per_unit": round(g / q, 4) if q > 0 and g > 0 else None,
                }
            )
        result[model_id] = sorted(items, key=lambda x: -x["events"])
    return result


# ---------------------------------------------------------------------------- service probes


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(4.0, connect=2.0), trust_env=False, transport=TRANSPORT)


async def _probe(name: str, url: str, parse) -> dict[str, Any]:
    start = time.perf_counter()
    try:
        async with _client() as c:
            r = await c.get(url)
        latency = round((time.perf_counter() - start) * 1000)
        body: Any = None
        try:
            body = r.json()
        except ValueError:
            body = None
        ok = r.status_code < 400
        detail, extra = parse(r.status_code, body) if body is not None else (f"HTTP {r.status_code}", {})
        return {"name": name, "ok": ok, "latency_ms": latency, "detail": detail, **extra}
    except httpx.HTTPError as e:
        return {"name": name, "ok": False, "latency_ms": None, "detail": type(e).__name__}


def _llm(_status: int, body: Any) -> tuple[str, dict[str, Any]]:
    data = body.get("data") if isinstance(body, dict) else None
    served = [str(m.get("root") or m.get("id")) for m in data or [] if isinstance(m, dict)]
    return (", ".join(served)[:300] or "no model loaded"), {"served": served[:5]}


def _tei(status: int, _body: Any) -> tuple[str, dict[str, Any]]:
    return ("ready" if status < 400 else f"HTTP {status}"), {}


def _comfy(_status: int, body: Any) -> tuple[str, dict[str, Any]]:
    devices = []
    for d in (body or {}).get("devices") or []:
        if not isinstance(d, dict):
            continue
        devices.append(
            {
                "name": str(d.get("name", ""))[:120],
                "vram_total_mb": round(float(d.get("vram_total") or 0) / 1024**2),
                "vram_free_mb": round(float(d.get("vram_free") or 0) / 1024**2),
            }
        )
    version = str(((body or {}).get("system") or {}).get("comfyui_version") or "")[:40]
    return (f"ComfyUI {version}".strip() if version else "ready"), {"devices": devices}


def _speech(status: int, body: Any) -> tuple[str, dict[str, Any]]:
    if not isinstance(body, dict):
        return f"HTTP {status}", {}
    state = str(body.get("status") or ("ready" if status < 400 else "loading"))[:60]
    models = body.get("models")
    loaded = (
        {str(k): bool(v.get("ready")) if isinstance(v, dict) else bool(v) for k, v in models.items()}
        if isinstance(models, dict)
        else {}
    )
    return state, {"models": loaded}


async def probe_services() -> list[dict[str, Any]]:
    """Reachability of every inference service, with the GPU memory ComfyUI reports."""
    s = get_settings()
    gpu_mode = s.gpu_count > 0
    checks = [
        ("llm", "chat model", s.llm_base_url.rstrip("/") + "/models", _llm),
        ("embed", "embeddings", s.embed_base_url.rstrip("/") + "/health", _tei),
        ("rerank", "reranker", s.rerank_base_url.rstrip("/") + "/health", _tei),
        ("comfyui", "image and video (ComfyUI)", s.comfyui_base_url.rstrip("/") + "/system_stats", _comfy),
        ("speech", "speech", s.speech_base_url.rstrip("/") + "/health", _speech),
    ]
    results = await asyncio.gather(*[_probe(key, url, parse) for key, _label, url, parse in checks])
    out = []
    for (key, label, _url, _parse), r in zip(checks, results, strict=True):
        expected = gpu_mode or key not in GPU_ONLY_SERVICES
        out.append({**r, "service": key, "name": label, "expected": expected})
    return out
