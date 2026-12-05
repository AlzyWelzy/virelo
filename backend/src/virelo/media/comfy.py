# SPDX-License-Identifier: AGPL-3.0-or-later
"""Async client for the ComfyUI service: fill a workflow template, queue it, wait, download the outputs.

A template is two files in the workflows directory (services/comfyui/workflows):

  <name>.json         the workflow in ComfyUI's API format ({node_id: {class_type, inputs}})
  <name>.params.json  the sidecar: which node inputs are parameters, their types, defaults and bounds,
                      the output nodes, and the model files the workflow loads (with their licences)

Sidecar parameter types: string, int, float, seed (random when not given), image (bytes, uploaded to
ComfyUI's input folder first). Each parameter lists its targets as [node_id, input_name] pairs.

Typical use in a Temporal activity:

    async with ComfyClient() as comfy:
        result = await comfy.run("flux_schnell_t2i", {"prompt": "a lighthouse at dusk"},
                                 heartbeat=lambda info: activity.heartbeat(info))
    # store result.outputs[0].data in object storage; return its key, result.seed and result.timings
"""

from __future__ import annotations

import asyncio
import copy
import json
import mimetypes
import secrets
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self

import httpx

from virelo.media.errors import MediaError, MediaTimeout, MediaUnavailable, is_retryable_status
from virelo.media.settings import get_media_settings

MAX_SEED = 2**48 - 1  # within ComfyUI's range and exact in JSON numbers everywhere
MODEL_EXTENSIONS = (".safetensors", ".sft", ".pth", ".pt", ".ckpt", ".gguf", ".bin")
PARAM_TYPES = {"string", "int", "float", "seed", "image", "bool"}


class ComfyError(MediaError):
    """ComfyUI rejected the workflow or failed while running it."""

    def __init__(self, message: str, *, details: Any = None, **kw: Any) -> None:
        super().__init__(message, **kw)
        self.details = details


@dataclass(frozen=True)
class ParamSpec:
    name: str
    type: str
    targets: tuple[tuple[str, str], ...]
    required: bool = False
    default: Any = None
    min: float | None = None
    max: float | None = None
    multiple_of: int | None = None
    max_length: int | None = None
    description: str = ""


@dataclass(frozen=True)
class WorkflowTemplate:
    name: str
    graph: dict[str, Any]
    params: dict[str, ParamSpec]
    outputs: tuple[str, ...]
    kind: str = "image"
    models: tuple[dict[str, Any], ...] = ()
    meta: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, name: str, graph: dict[str, Any], sidecar: Mapping[str, Any]) -> WorkflowTemplate:
        params: dict[str, ParamSpec] = {}
        for pname, spec in (sidecar.get("params") or {}).items():
            ptype = spec.get("type", "string")
            if ptype not in PARAM_TYPES:
                raise ValueError(f"{name}: parameter {pname!r} has unknown type {ptype!r}")
            targets = tuple((str(n), str(i)) for n, i in spec.get("targets", []))
            if not targets:
                raise ValueError(f"{name}: parameter {pname!r} has no targets")
            for node_id, inp in targets:
                if node_id not in graph:
                    raise ValueError(f"{name}: parameter {pname!r} targets missing node {node_id}")
                if inp not in graph[node_id].get("inputs", {}):
                    raise ValueError(f"{name}: parameter {pname!r} targets missing input {node_id}.{inp}")
            params[pname] = ParamSpec(
                name=pname,
                type=ptype,
                targets=targets,
                required=bool(spec.get("required", False)),
                default=spec.get("default"),
                min=spec.get("min"),
                max=spec.get("max"),
                multiple_of=spec.get("multiple_of"),
                max_length=spec.get("max_length"),
                description=spec.get("description", ""),
            )
        outputs = tuple(str(o) for o in sidecar.get("outputs", []))
        for o in outputs:
            if o not in graph:
                raise ValueError(f"{name}: output node {o} is not in the workflow")
        meta = {k: v for k, v in sidecar.items() if k not in ("params", "outputs", "models", "kind")}
        return cls(
            name=name,
            graph=graph,
            params=params,
            outputs=outputs,
            kind=sidecar.get("kind", "image"),
            models=tuple(sidecar.get("models", [])),
            meta=meta,
        )

    @classmethod
    def load(cls, name: str, directory: Path | None = None) -> WorkflowTemplate:
        if not name.replace("_", "").replace("-", "").isalnum():
            raise ValueError(f"invalid template name {name!r}")
        d = directory or get_media_settings().workflows_dir
        graph = json.loads((d / f"{name}.json").read_text())
        sidecar = json.loads((d / f"{name}.params.json").read_text())
        return cls.from_dict(name, graph, sidecar)

    def fill(self, values: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return (graph with parameters applied, the resolved parameter values).

        Image parameters must already be replaced by the uploaded file name. Raises MediaError
        (not retryable) for unknown, missing or out-of-range parameters.
        """
        unknown = set(values) - set(self.params)
        if unknown:
            raise MediaError(f"{self.name}: unknown parameters {sorted(unknown)}")
        graph = copy.deepcopy(self.graph)
        resolved: dict[str, Any] = {}
        for p in self.params.values():
            value = values.get(p.name)
            if value is None:
                if p.type == "seed":
                    value = secrets.randbelow(MAX_SEED + 1)
                elif p.default is not None:
                    value = p.default
                elif p.required:
                    raise MediaError(f"{self.name}: parameter {p.name!r} is required")
                else:
                    continue  # keep the template's own value
            value = _coerce(self.name, p, value)
            resolved[p.name] = value
            for node_id, inp in p.targets:
                graph[node_id]["inputs"][inp] = value
        return graph, resolved


def _coerce(template: str, p: ParamSpec, value: Any) -> Any:
    where = f"{template}: parameter {p.name!r}"
    if p.type in ("int", "seed"):
        if isinstance(value, bool) or not isinstance(value, int | float) or int(value) != value:
            raise MediaError(f"{where} must be an integer")
        value = int(value)
        if p.type == "seed" and not 0 <= value <= MAX_SEED:
            raise MediaError(f"{where} must be between 0 and {MAX_SEED}")
        if p.multiple_of and value % p.multiple_of:
            raise MediaError(f"{where} must be a multiple of {p.multiple_of}")
    elif p.type == "float":
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise MediaError(f"{where} must be a number")
        value = float(value)
    elif p.type == "bool":
        if not isinstance(value, bool):
            raise MediaError(f"{where} must be true or false")
    elif p.type in ("string", "image"):
        if not isinstance(value, str):
            raise MediaError(f"{where} must be a string")
        if p.max_length is not None and len(value) > p.max_length:
            raise MediaError(f"{where} is longer than {p.max_length} characters")
    if p.type in ("int", "float"):
        if p.min is not None and value < p.min:
            raise MediaError(f"{where} must be at least {p.min}")
        if p.max is not None and value > p.max:
            raise MediaError(f"{where} must be at most {p.max}")
    return value


@dataclass
class ComfyOutput:
    node_id: str
    filename: str
    subfolder: str
    type: str
    content_type: str
    data: bytes


@dataclass
class ComfyResult:
    prompt_id: str
    workflow: str
    seed: int | None
    params: dict[str, Any]
    models: list[str]
    outputs: list[ComfyOutput]
    timings: dict[str, float]


def model_files(graph: Mapping[str, Any]) -> list[str]:
    """Model file names the workflow loads: every string input that names a weights file."""
    found = []
    for node in graph.values():
        for v in (node.get("inputs") or {}).values():
            if isinstance(v, str) and v.lower().endswith(MODEL_EXTENSIONS) and v not in found:
                found.append(v)
    return found


def _image_ext(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return ".png"
    if data.startswith(b"\xff\xd8"):
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    raise MediaError("image parameter is not a PNG, JPEG or WebP file")


def _execution_error(status: Mapping[str, Any]) -> str:
    for msg in status.get("messages") or []:
        if isinstance(msg, list | tuple) and len(msg) == 2 and msg[0] == "execution_error":
            d = msg[1] or {}
            return f"{d.get('node_type', '?')} (node {d.get('node_id', '?')}): {d.get('exception_message', '').strip()}"
        if isinstance(msg, list | tuple) and msg and msg[0] == "execution_interrupted":
            return "workflow was interrupted (cancelled)"
    return "workflow failed"


def _server_times(status: Mapping[str, Any]) -> dict[str, float]:
    stamps = {}
    for msg in status.get("messages") or []:
        if isinstance(msg, list | tuple) and len(msg) == 2 and isinstance(msg[1], dict):
            ts = msg[1].get("timestamp")
            if ts is not None:
                stamps[msg[0]] = ts / 1000.0
    start = stamps.get("execution_start")
    end = stamps.get("execution_success") or stamps.get("execution_error")
    return {"execution_s": round(end - start, 3)} if start and end else {}


class ComfyClient:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        workflows_dir: Path | None = None,
        job_timeout: float | None = None,
        poll_interval: float | None = None,
    ) -> None:
        s = get_media_settings()
        self.base_url = (base_url or s.comfyui_url).rstrip("/")
        self.workflows_dir = workflows_dir or s.workflows_dir
        self.job_timeout = job_timeout if job_timeout is not None else s.comfyui_job_timeout
        self.poll_interval = poll_interval if poll_interval is not None else s.comfyui_poll_interval
        self.client_id = uuid.uuid4().hex
        self._own = client is None
        self._http = client or httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._own:
            await self._http.aclose()

    async def _request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            r = await self._http.request(method, f"{self.base_url}{path}", **kw)
        except httpx.TimeoutException as e:
            raise MediaUnavailable(f"ComfyUI timed out on {path}: {e}") from e
        except httpx.TransportError as e:
            raise MediaUnavailable(f"ComfyUI is unreachable: {e}") from e
        if r.status_code >= 400:
            details: Any = None
            try:
                details = r.json()
            except ValueError:
                details = r.text[:2000]
            msg = f"ComfyUI {method} {path} returned {r.status_code}"
            if isinstance(details, dict) and isinstance(details.get("error"), dict):
                msg += f": {details['error'].get('message', '')}"
            if is_retryable_status(r.status_code):
                raise MediaUnavailable(msg, status=r.status_code)
            raise ComfyError(msg, details=details, status=r.status_code)
        return r

    # ------------------------------------------------------------------ low-level API
    async def health(self) -> dict[str, Any]:
        return (await self._request("GET", "/system_stats")).json()

    async def upload_image(self, data: bytes, name: str | None = None) -> str:
        """Upload to ComfyUI's input folder; return the value a LoadImage node expects."""
        filename = name or f"virelo-{uuid.uuid4().hex}{_image_ext(data)}"
        r = await self._request(
            "POST",
            "/upload/image",
            files={
                "image": (filename, data, mimetypes.guess_type(filename)[0] or "application/octet-stream")
            },
            data={"type": "input", "overwrite": "true"},
        )
        info = r.json()
        return f"{info['subfolder']}/{info['name']}" if info.get("subfolder") else info["name"]

    async def queue(self, graph: dict[str, Any]) -> str:
        r = await self._request("POST", "/prompt", json={"prompt": graph, "client_id": self.client_id})
        body = r.json()
        if body.get("node_errors"):
            raise ComfyError("ComfyUI rejected the workflow", details=body["node_errors"])
        return body["prompt_id"]

    async def history(self, prompt_id: str) -> dict[str, Any] | None:
        body = (await self._request("GET", f"/history/{prompt_id}")).json()
        return body.get(prompt_id)

    async def wait(
        self,
        prompt_id: str,
        *,
        timeout: float | None = None,
        heartbeat: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]:
        """Poll /history until the prompt finishes. Raises ComfyError on failure, MediaTimeout on timeout."""
        deadline = time.monotonic() + (timeout if timeout is not None else self.job_timeout)
        delay = min(0.25, self.poll_interval)
        while True:
            entry = await self.history(prompt_id)
            status = (entry or {}).get("status") or {}
            if entry and (status.get("completed") or status.get("status_str") in ("success", "error")):
                if status.get("status_str") == "error":
                    raise ComfyError(_execution_error(status), details=status.get("messages"))
                return entry
            if heartbeat is not None:
                heartbeat({"prompt_id": prompt_id, "state": "running" if entry else "queued"})
            if time.monotonic() > deadline:
                await self.cancel(prompt_id)
                raise MediaTimeout(f"ComfyUI job {prompt_id} did not finish in time")
            await asyncio.sleep(delay)
            delay = min(delay * 2, self.poll_interval)

    async def download(self, filename: str, subfolder: str = "", type: str = "output") -> bytes:
        r = await self._request(
            "GET", "/view", params={"filename": filename, "subfolder": subfolder, "type": type}
        )
        return r.content

    async def cancel(self, prompt_id: str) -> None:
        """Remove the prompt from the queue, or interrupt it if it is running. Best effort."""
        for path, body in (("/queue", {"delete": [prompt_id]}), ("/interrupt", {"prompt_id": prompt_id})):
            try:
                await self._request("POST", path, json=body)
            except MediaError:
                pass

    async def idle(self) -> bool:
        """True when ComfyUI has nothing running or queued."""
        body = (await self._request("GET", "/queue")).json()
        return not body.get("queue_running") and not body.get("queue_pending")

    async def free_memory(self) -> None:
        """Ask ComfyUI to unload its cached models (it reloads them, from the page cache, on the next job)."""
        await self._request("POST", "/free", json={"unload_models": True, "free_memory": True})

    async def forget(self, prompt_id: str) -> None:
        try:
            await self._request("POST", "/history", json={"delete": [prompt_id]})
        except MediaError:
            pass

    # ------------------------------------------------------------------ high-level
    def template(self, name: str) -> WorkflowTemplate:
        return WorkflowTemplate.load(name, self.workflows_dir)

    async def run(
        self,
        template: str | WorkflowTemplate,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
        heartbeat: Callable[[dict[str, Any]], Any] | None = None,
        forget: bool = True,
    ) -> ComfyResult:
        """Fill the template, queue it, wait for it and download its outputs."""
        t0 = time.monotonic()
        tpl = self.template(template) if isinstance(template, str) else template
        values = dict(params or {})
        for p in tpl.params.values():
            v = values.get(p.name)
            if p.type == "image" and isinstance(v, bytes | bytearray):
                values[p.name] = await self.upload_image(bytes(v))
        graph, resolved = tpl.fill(values)
        t_submit = time.monotonic()
        prompt_id = await self.queue(graph)
        try:
            entry = await self.wait(prompt_id, timeout=timeout, heartbeat=heartbeat)
            t_done = time.monotonic()
            outputs = await self._collect(tpl, entry)
        except asyncio.CancelledError:
            await self.cancel(prompt_id)
            raise
        if forget:
            await self.forget(prompt_id)
        t_end = time.monotonic()
        timings = {
            "prepare_s": round(t_submit - t0, 3),
            "wait_s": round(t_done - t_submit, 3),
            "download_s": round(t_end - t_done, 3),
            "total_s": round(t_end - t0, 3),
            **_server_times(entry.get("status") or {}),
        }
        seed_param = next((p.name for p in tpl.params.values() if p.type == "seed"), None)
        return ComfyResult(
            prompt_id=prompt_id,
            workflow=tpl.name,
            seed=resolved.get(seed_param) if seed_param else None,
            params={k: v for k, v in resolved.items() if tpl.params[k].type != "image"},
            models=model_files(graph),
            outputs=outputs,
            timings=timings,
        )

    async def _collect(self, tpl: WorkflowTemplate, entry: Mapping[str, Any]) -> list[ComfyOutput]:
        node_outputs: Mapping[str, Any] = entry.get("outputs") or {}
        wanted = tpl.outputs or tuple(node_outputs)
        result: list[ComfyOutput] = []
        for node_id in wanted:
            for items in (node_outputs.get(node_id) or {}).values():
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not (isinstance(item, dict) and "filename" in item):
                        continue
                    if item.get("type", "output") != "output":
                        continue  # previews
                    data = await self.download(item["filename"], item.get("subfolder", ""), "output")
                    result.append(
                        ComfyOutput(
                            node_id=node_id,
                            filename=item["filename"],
                            subfolder=item.get("subfolder", ""),
                            type="output",
                            content_type=mimetypes.guess_type(item["filename"])[0]
                            or "application/octet-stream",
                            data=data,
                        )
                    )
        if not result:
            raise ComfyError(f"{tpl.name}: the workflow finished without output files")
        return result
