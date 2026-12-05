# SPDX-License-Identifier: AGPL-3.0-or-later
"""What goes into a package and what comes out of one.

- `collect_export`: read the chosen workspace items (as the user, so row-level security applies) and turn
  them into package items and files. Secrets never leave: automation secrets are exported as names only,
  literal credentials found in HTTP headers are replaced by secret references, email addresses are replaced
  by "me", and files of video templates become placeholders.
- `analyse`: the preview of an import: signature and trust, policy, compatibility, each item's conflicts with
  what the workspace already has (with a field-level diff), and a security review (high-risk tools, network
  hosts, secrets to fill in).
- `apply`: perform the import with the importer's decisions (create / rename / skip / replace per item, and
  which high-risk tools to allow). Imported agents never get high-risk tools without explicit confirmation and
  are not offered for delegation until someone turns that on; imported automations always arrive disabled.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from virelo import __version__
from virelo.hub import manifest as M
from virelo.hub.archive import Package
from virelo.hub.policy import HubPolicy, policy_problems
from virelo.hub.signing import SignatureCheck, verify

MEDIA_TOOLS = frozenset({"create_image", "create_speech", "create_video", "create_video_edit"})
SECRET_REF = re.compile(
    r"secrets\s*(?:\.\s*([A-Za-z_][A-Za-z0-9_]*)|\[\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]\s*\])"
)
SENSITIVE_NAME = re.compile(
    r"authorization|token|secret|passw|api[-_]?key|cookie|session|signature|bearer", re.IGNORECASE
)
MAX_DOC_BYTES = 20 * 1024**2
MAX_BRAND_FILE_BYTES = 20 * 1024**2
MAX_GRAPH_BYTES = 512 * 1024
Action = Literal["create", "rename", "skip", "replace"]


def ref(kind: str, key: str) -> str:
    return f"{kind}:{key}"


def _slug(name: str, fallback: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60].strip("-")
    return s or fallback


def _unique(base: str, taken: set[str], limit: int = 60) -> str:
    if base not in taken:
        return base
    for n in range(2, 10_000):
        cand = f"{base[: limit - len(str(n)) - 1]}-{n}"
        if cand not in taken:
            return cand
    raise ValueError("no free name")


def _unique_name(base: str, taken: set[str], limit: int) -> str:
    if base not in taken:
        return base
    for n in range(2, 10_000):
        cand = f"{base[: limit - len(str(n)) - 3]} ({n})"
        if cand not in taken:
            return cand
    raise ValueError("no free name")


# ---------------------------------------------------------------------------- tools


def tool_info(name: str) -> dict[str, Any]:
    from virelo.agents import registry

    t = registry.BY_NAME.get(name)
    if t is None:
        return {"name": name, "known": False, "risk": "high" if name in MEDIA_TOOLS else "unknown"}
    return {"name": name, "known": True, "risk": t.risk, "category": t.category, "title": t.title}


def tool_sensitive(name: str) -> bool:
    """High-risk tools (anything that changes something outside Virelo: HTTP writes, code changes, commands,
    commits) and media generation (uses GPU quotas). Imported agents only get these with confirmation."""
    from virelo.agents import registry

    t = registry.BY_NAME.get(name)
    if t is None:
        return True
    return t.risk == "high" or t.category == "media" or name in MEDIA_TOOLS


# ---------------------------------------------------------------------------- automations


def secret_refs(graph: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for m in SECRET_REF.finditer(json.dumps(graph)):
        name = m.group(1) or m.group(2)
        if name and name not in found:
            found.append(name)
    return found


def network_hosts(graph: dict[str, Any]) -> list[str]:
    """Hosts the workflow's HTTP and fetch steps call (where the URL is not computed by a template)."""
    hosts: list[str] = []
    for n in graph.get("nodes") or []:
        if not isinstance(n, dict) or n.get("type") not in ("http.request", "tool.fetch_url"):
            continue
        url = str((n.get("config") or {}).get("url") or "")
        prefix = url.split("{{", 1)[0]
        p = urlparse(prefix)
        complete = prefix == url or "/" in prefix[len(p.scheme) + 3 :]
        host = p.hostname if p.scheme in ("http", "https") and complete else None
        label = host or "(computed URL)"
        if label not in hosts:
            hosts.append(label)
    return hosts


def _secret_name(text: str) -> str:
    s = re.sub(r"[^A-Z0-9]+", "_", text.upper()).strip("_") or "SECRET"
    if not s[0].isalpha():
        s = "S_" + s
    return s[:64]


def sanitise_graph(graph: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Remove anything secret or personal from an automation graph before it is shared.

    Returns (clean graph, warnings, secret names introduced). Literal values of credential-looking HTTP headers
    become `{{ secrets.NAME }}` references; credential-looking literal config values are emptied; email
    recipients become "me" (the person who runs the workflow).
    """
    g = copy.deepcopy(graph)
    warnings: list[str] = []
    introduced: list[str] = []
    for n in g.get("nodes") or []:
        if not isinstance(n, dict):
            continue
        cfg = n.get("config") if isinstance(n.get("config"), dict) else {}
        nid = str(n.get("id") or "node")
        if n.get("type") == "http.request" and isinstance(cfg.get("headers"), dict):
            for h, v in list(cfg["headers"].items()):
                if SENSITIVE_NAME.search(h) and isinstance(v, str) and "secrets" not in v:
                    name = _secret_name(f"{nid}_{h}")
                    cfg["headers"][h] = "{{ secrets." + name + " }}"
                    introduced.append(name)
                    warnings.append(
                        f"Step '{nid}': the {h} header had a literal value; it was replaced by the secret {name}."
                    )
        for k, v in list(cfg.items()):
            if (
                k != "headers"
                and SENSITIVE_NAME.search(k)
                and isinstance(v, str)
                and v
                and "secrets" not in v
            ):
                cfg[k] = ""
                warnings.append(f"Step '{nid}': the value of '{k}' looked like a credential and was removed.")
        if n.get("type") in ("email.send", "notify") and isinstance(cfg.get("to"), list):
            cleaned = ["me" if "@" in str(t) else t for t in cfg["to"]]
            if cleaned != cfg["to"]:
                cfg["to"] = list(dict.fromkeys(cleaned))
                warnings.append(f"Step '{nid}': email addresses were replaced by 'me'.")
        if isinstance(cfg.get("url"), str):
            u = urlparse(cfg["url"])
            if "@" in u.netloc:
                cfg["url"] = u._replace(netloc=u.netloc.rsplit("@", 1)[1]).geturl()
                warnings.append(f"Step '{nid}': credentials in the URL were removed.")
    return g, warnings, introduced


# ---------------------------------------------------------------------------- export


class ExportSelection(BaseModel):
    agents: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    automations: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    video_templates: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    brand_kits: list[uuid.UUID] = Field(default_factory=list, max_length=50)
    library_items: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    knowledge: list[uuid.UUID] = Field(default_factory=list, max_length=50)
    include_documents: bool = True

    def empty(self) -> bool:
        return not (
            self.agents
            or self.automations
            or self.video_templates
            or self.brand_kits
            or self.library_items
            or self.knowledge
        )


class ExportRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    version: str = Field(default="1.0.0", max_length=64)
    licence: str = Field(min_length=1, max_length=200)
    author: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    homepage: str = Field(default="", max_length=500)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    min_virelo_version: str = Field(default=__version__, max_length=64)
    sign: bool = True
    items: ExportSelection


@dataclass
class Collected:
    contents: list[dict[str, Any]] = field(default_factory=list)
    files: dict[str, bytes] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    keys: dict[str, set[str]] = field(default_factory=dict)

    def key(self, kind: str, base: str) -> str:
        taken = self.keys.setdefault(kind, set())
        k = _unique(_slug(base, kind.replace("_", "-"))[:60], taken)
        taken.add(k)
        return k

    def add(self, kind: str, key: str, name: str, item: dict[str, Any]) -> None:
        path = f"items/{M.KIND_DIRS[kind]}/{key}.json"
        self.files[path] = (json.dumps(item, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()
        self.contents.append({"kind": kind, "key": key, "name": name[:200], "path": path})


def permissions_of(items: dict[tuple[str, str], Any]) -> dict[str, list[str]]:
    tools: list[str] = []
    hosts: list[str] = []
    secrets: list[str] = []
    for (kind, _key), it in items.items():
        if kind == "agent" and isinstance(it, dict):
            for t in it.get("tools") or []:
                if t not in tools:
                    tools.append(t)
        if kind == "automation" and isinstance(it, dict):
            g = it.get("graph") if isinstance(it.get("graph"), dict) else {}
            for h in network_hosts(g):
                if h not in hosts:
                    hosts.append(h)
            for sname in secret_refs(g):
                if sname not in secrets:
                    secrets.append(sname)
    return {
        "tools": tools,
        "sensitive_tools": [t for t in tools if tool_sensitive(t)],
        "network_hosts": hosts,
        "secrets": secrets,
    }


async def collect_export(s, ws_id: uuid.UUID, sel: ExportSelection, read_bytes) -> Collected:
    """Build package items from workspace rows. `s` is a session with the exporting user's RLS;
    `read_bytes(storage_key, max_bytes)` reads a stored file."""
    from virelo.db.models import Asset, KnowledgeCollection, KnowledgeDocument
    from virelo.db.models_agents import Agent, AgentVersion
    from virelo.db.models_automation import Automation, AutomationSecret, AutomationVersion
    from virelo.db.models_creative import BrandKit, VideoTemplate
    from virelo.db.models_hub import HubLibraryItem

    out = Collected()

    async def rows(model, ids):
        if not ids:
            return []
        found = (await s.scalars(select(model).where(model.id.in_(ids), model.workspace_id == ws_id))).all()
        if len(found) != len(set(ids)):
            raise LookupError(
                f"Some selected items were not found in this workspace ({model.__tablename__})."
            )
        return sorted(found, key=lambda r: r.name)

    # Knowledge first: agents refer to the seeds by key.
    seed_keys: dict[uuid.UUID, str] = {}
    for c in await rows(KnowledgeCollection, sel.knowledge):
        key = out.key("knowledge", c.name)
        seed_keys[c.id] = key
        docs = []
        for d in (
            await s.scalars(
                select(KnowledgeDocument)
                .where(KnowledgeDocument.collection_id == c.id)
                .order_by(KnowledgeDocument.created_at)
            )
        ).all():
            if d.asset_id is None:
                if d.source_url.startswith(("http://", "https://")):
                    docs.append({"title": d.title[:300], "url": d.source_url[:2000]})
                continue
            if not sel.include_documents:
                continue
            a = await s.get(Asset, d.asset_id)
            if a is None:
                out.warnings.append(f"{c.name}: '{d.title}' has no file any more and was left out.")
                continue
            ext = "." + a.name.rsplit(".", 1)[-1].lower() if "." in a.name else ""
            if ext not in M.DOC_EXTENSIONS:
                out.warnings.append(
                    f"{c.name}: '{a.name}' is not a supported document type and was left out."
                )
                continue
            if a.size_bytes > MAX_DOC_BYTES:
                out.warnings.append(f"{c.name}: '{a.name}' is larger than 20 MB and was left out.")
                continue
            fname = _unique(_safe_file(a.name), {p.rsplit("/", 1)[-1] for p in out.files if f"/{key}/" in p})
            path = f"files/knowledge/{key}/{fname}"
            out.files[path] = await read_bytes(a.storage_key, MAX_DOC_BYTES)
            docs.append({"title": d.title[:300], "file": path})
        out.add("knowledge", key, c.name, {"name": c.name, "description": c.description, "documents": docs})

    for a in await rows(Agent, sel.agents):
        cfg = (
            await s.scalar(
                select(AgentVersion.config).where(
                    AgentVersion.agent_id == a.id, AgentVersion.version == a.current_version
                )
            )
        ) or {}
        kids = cfg.get("knowledge_collection_ids")
        knowledge: Any
        if kids is None:
            knowledge = "all"
        else:
            mapped = [seed_keys[uuid.UUID(str(k))] for k in kids if uuid.UUID(str(k)) in seed_keys]
            if len(mapped) < len(kids):
                out.warnings.append(
                    f"Agent {a.name}: knowledge collections not included in the package were left out."
                )
            knowledge = mapped or "none"
        key = out.key("agent", a.slug)
        out.add(
            "agent",
            key,
            a.name,
            {
                "name": a.name,
                "slug": a.slug,
                "avatar": a.avatar,
                "color": a.color,
                "description": str(cfg.get("description") or ""),
                "instructions": str(cfg.get("instructions") or ""),
                "tools": list(cfg.get("tools") or []),
                "approval_tools": list(cfg.get("approval_tools") or []),
                "knowledge": knowledge,
                "temperature": float(cfg.get("temperature", 0.4)),
                "max_tokens": int(cfg.get("max_tokens") or 2048),
                "delegable": bool(a.delegable),
            },
        )

    for au in await rows(Automation, sel.automations):
        graph = (
            await s.scalar(
                select(AutomationVersion.graph).where(
                    AutomationVersion.automation_id == au.id, AutomationVersion.version == au.version
                )
            )
        ) or {"nodes": [], "edges": []}
        clean, warns, _introduced = sanitise_graph(graph)
        out.warnings += [f"Automation {au.name}: {w}" for w in warns]
        hosts_by_secret = {
            r.name: list(r.allowed_hosts or [])
            for r in (
                await s.scalars(select(AutomationSecret).where(AutomationSecret.workspace_id == ws_id))
            ).all()
        }
        secrets = [
            {"name": n, "allowed_hosts": hosts_by_secret.get(n, [])[:20], "description": ""}
            for n in secret_refs(clean)
            if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", n)
        ]
        key = out.key("automation", au.name)
        out.add(
            "automation",
            key,
            au.name,
            {"name": au.name, "description": au.description, "graph": clean, "secrets": secrets},
        )

    for t in await rows(VideoTemplate, sel.video_templates):
        timeline, n = _placeholders_for_files(t.timeline or {})
        if n:
            out.warnings.append(
                f"Video template {t.name}: {n} file(s) became placeholders (files are not shared in templates)."
            )
        key = out.key("video_template", t.name)
        out.add(
            "video_template",
            key,
            t.name,
            {"name": t.name, "description": t.description, "preset": t.preset, "timeline": timeline},
        )

    for k in await rows(BrandKit, sel.brand_kits):
        key = out.key("brand_kit", k.name)
        item: dict[str, Any] = {
            "name": k.name,
            "style": dict(k.style or {}),
            "fonts": [],
            "missing_files": [],
        }
        used: set[str] = set()

        async def pack(
            asset_id, what: str, item: dict[str, Any] = item, used: set[str] = used, key: str = key
        ) -> str | None:
            if asset_id is None:
                return None
            a = await s.get(Asset, asset_id)
            if a is None or a.workspace_id != ws_id:
                item["missing_files"].append(f"{what} (deleted)")
                return None
            if a.size_bytes > MAX_BRAND_FILE_BYTES:
                item["missing_files"].append(f"{what}: {a.name} (larger than 20 MB)")
                return None
            fname = _unique(_safe_file(a.name), used)
            used.add(fname)
            path = f"files/brand_kits/{key}/{fname}"
            out.files[path] = await read_bytes(a.storage_key, MAX_BRAND_FILE_BYTES)
            return path

        for f in k.fonts or []:
            path = await pack(_uuid(f.get("asset_id")), f"font {f.get('family', '')}")
            if path:
                item["fonts"].append(
                    {
                        "file": path,
                        "family": str(f.get("family") or "Font")[:100],
                        "role": f.get("role") if f.get("role") in ("heading", "body", "caption") else "body",
                        "format": f.get("format") if f.get("format") in ("ttf", "otf") else "ttf",
                    }
                )
        for attr, what in (
            ("logo_light", "light logo"),
            ("logo_dark", "dark logo"),
            ("intro", "intro"),
            ("outro", "outro"),
        ):
            item[attr] = await pack(getattr(k, f"{attr}_asset_id"), what)
        if item["missing_files"]:
            out.warnings.append(f"Brand kit {k.name}: not included: {', '.join(item['missing_files'])}.")
        out.add("brand_kit", key, k.name, item)

    for li in await rows(HubLibraryItem, sel.library_items):
        key = out.key(li.kind, li.slug)
        data = dict(li.data or {})
        body = {"name": li.name, "slug": li.slug, "description": li.description}
        if li.kind == "studio_template":
            body |= {"media": data.get("media", "image"), "params": data.get("params") or {}}
        else:
            body |= {"prompts": data.get("prompts") or []}
        out.add(li.kind, key, li.name, body)
    return out


def _uuid(v: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(v))
    except (TypeError, ValueError):
        return None


def _safe_file(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._()+-]+", "-", name).strip(".-")[:120]
    return base if base and base[0].isalnum() else f"f{base}"[:120] or "file"


def _placeholders_for_files(timeline: dict[str, Any]) -> tuple[dict[str, Any], int]:
    t = copy.deepcopy(timeline)
    n = 0
    sources = [*(t.get("clips") or []), *(t.get("audio") or [])]
    if isinstance(t.get("captions"), dict):
        sources.append(t["captions"])
    for src in sources:
        if isinstance(src, dict) and src.get("asset_id"):
            n += 1
            src.pop("asset_id", None)
            src["placeholder"] = src.get("placeholder") or f"file_{n}"
    return t, n


def build_manifest(req: ExportRequest, col: Collected, items: dict[tuple[str, str], Any]) -> dict[str, Any]:
    kinds = sorted({c["kind"] for c in col.contents}, key=M.KINDS.index)
    return {
        "format": M.FORMAT,
        "name": req.name,
        "version": req.version,
        "licence": req.licence,
        "author": req.author,
        "description": req.description,
        "homepage": req.homepage,
        "keywords": req.keywords,
        "kinds": kinds,
        "min_virelo_version": req.min_virelo_version,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "generator": f"virelo {__version__}",
        "contents": col.contents,
        "permissions": permissions_of(items),
    }


# ---------------------------------------------------------------------------- analysis


class ItemDecision(BaseModel):
    action: Action | None = None
    # High-risk tools of this agent that the importer explicitly allows.
    confirm_tools: list[str] = Field(default_factory=list, max_length=100)


class ApplyIn(BaseModel):
    items: dict[str, ItemDecision] = Field(default_factory=dict)
    # Required when the signer of an already-installed package changed.
    accept_signer_change: bool = False
    # Required for packages that are unsigned or whose signer is not trusted by an administrator.
    acknowledge_unverified: bool = False


@dataclass
class Existing:
    """What the workspace already has, keyed the way package items are matched."""

    agents: dict[str, Any] = field(default_factory=dict)  # slug -> Agent
    agent_configs: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    automations: dict[str, Any] = field(default_factory=dict)  # name -> Automation
    automation_graphs: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    video_templates: dict[str, Any] = field(default_factory=dict)  # name -> VideoTemplate
    brand_kits: dict[str, Any] = field(default_factory=dict)  # name -> BrandKit
    library: dict[tuple[str, str], Any] = field(default_factory=dict)  # (kind, slug) -> HubLibraryItem
    knowledge: dict[str, Any] = field(default_factory=dict)  # name -> KnowledgeCollection
    secrets: set[str] = field(default_factory=set)
    installed: Any = None  # HubInstalledPackage of the same name

    def target(self, kind: str, it: Any) -> Any:
        if kind == "agent":
            return self.agents.get(it.slug)
        if kind == "automation":
            return self.automations.get(it.name)
        if kind == "video_template":
            return self.video_templates.get(it.name)
        if kind == "brand_kit":
            return self.brand_kits.get(it.name)
        if kind in ("studio_template", "prompt_library"):
            return self.library.get((kind, it.slug))
        if kind == "knowledge":
            return self.knowledge.get(it.name)
        return None


async def load_existing(s, ws_id: uuid.UUID, package_name: str) -> Existing:
    from sqlalchemy import and_

    from virelo.db.models import KnowledgeCollection
    from virelo.db.models_agents import Agent, AgentVersion
    from virelo.db.models_automation import Automation, AutomationSecret, AutomationVersion
    from virelo.db.models_creative import BrandKit, VideoTemplate
    from virelo.db.models_hub import HubInstalledPackage, HubLibraryItem

    ex = Existing()
    for a, cfg in (
        await s.execute(
            select(Agent, AgentVersion.config)
            .outerjoin(
                AgentVersion,
                and_(AgentVersion.agent_id == Agent.id, AgentVersion.version == Agent.current_version),
            )
            .where(Agent.workspace_id == ws_id)
        )
    ).all():
        ex.agents[a.slug] = a
        ex.agent_configs[a.id] = cfg or {}
    for au, g in (
        await s.execute(
            select(Automation, AutomationVersion.graph)
            .outerjoin(
                AutomationVersion,
                and_(
                    AutomationVersion.automation_id == Automation.id,
                    AutomationVersion.version == Automation.version,
                ),
            )
            .where(Automation.workspace_id == ws_id)
        )
    ).all():
        ex.automations.setdefault(au.name, au)
        ex.automation_graphs[au.id] = g or {}
    for t in (await s.scalars(select(VideoTemplate).where(VideoTemplate.workspace_id == ws_id))).all():
        ex.video_templates.setdefault(t.name, t)
    for k in (await s.scalars(select(BrandKit).where(BrandKit.workspace_id == ws_id))).all():
        ex.brand_kits.setdefault(k.name, k)
    for li in (await s.scalars(select(HubLibraryItem).where(HubLibraryItem.workspace_id == ws_id))).all():
        ex.library[(li.kind, li.slug)] = li
    for c in (
        await s.scalars(select(KnowledgeCollection).where(KnowledgeCollection.workspace_id == ws_id))
    ).all():
        ex.knowledge.setdefault(c.name, c)
    ex.secrets = set(
        await s.scalars(select(AutomationSecret.name).where(AutomationSecret.workspace_id == ws_id))
    )
    ex.installed = await s.scalar(
        select(HubInstalledPackage).where(
            HubInstalledPackage.workspace_id == ws_id, HubInstalledPackage.name == package_name
        )
    )
    return ex


def _short(v: Any, n: int = 300) -> Any:
    if isinstance(v, str) and len(v) > n:
        return v[:n] + "…"
    if isinstance(v, (dict, list)):
        s = json.dumps(v, sort_keys=True)
        return s[:n] + "…" if len(s) > n else v
    return v


def _diff(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for k in sorted(set(before) | set(after)):
        if before.get(k) != after.get(k):
            out.append({"field": k, "before": _short(before.get(k)), "after": _short(after.get(k))})
    return out


def _agent_config_view(cfg: dict[str, Any], name: str = "") -> dict[str, Any]:
    return {
        "name": name,
        "description": cfg.get("description", ""),
        "instructions": cfg.get("instructions", ""),
        "tools": list(cfg.get("tools") or []),
        "temperature": cfg.get("temperature"),
        "max_tokens": cfg.get("max_tokens"),
    }


def _check_item(kind: str, it: Any, pkg: Package, key: str) -> tuple[list[str], list[str], dict[str, Any]]:
    """(errors, warnings, review) for one parsed item."""
    errors: list[str] = []
    warnings: list[str] = []
    review: dict[str, Any] = {}
    if kind == "agent":
        from virelo.agents.config import check_slug

        unknown = [t for t in it.tools if tool_info(t)["risk"] == "unknown"]
        if unknown:
            warnings.append(f"Tools not available on this installation are left out: {', '.join(unknown)}.")
        tools = [t for t in dict.fromkeys(it.tools) if t not in unknown]
        review = {
            "tools": [tool_info(t) for t in tools],
            "sensitive_tools": [t for t in tools if tool_sensitive(t)],
            "dropped_tools": unknown,
            "knowledge": it.knowledge,
        }
        if err := check_slug(it.slug):
            warnings.append(f"The handle '{it.slug}' can't be used here ({err}); a new one will be chosen.")
        if isinstance(it.knowledge, list):
            missing = [k for k in it.knowledge if ("knowledge", k) not in pkg.items]
            if missing:
                warnings.append(f"Refers to knowledge collections not in the package: {', '.join(missing)}.")
    elif kind == "automation":
        from virelo.automation import graph as G

        if len(json.dumps(it.graph)) > MAX_GRAPH_BYTES:
            errors.append("The workflow is too large.")
        else:
            g, problems = G.validate(it.graph)
            if g is None:
                errors.append(f"The workflow can't be read: {problems[0].message if problems else 'invalid'}")
            elif problems:
                warnings += [f"Workflow check: {p.message}" for p in problems[:5]]
        _, leaks, _ = sanitise_graph(it.graph)
        if leaks:
            warnings.append("The workflow contains literal credentials or addresses; they will be removed.")
        review = {
            "secrets": secret_refs(it.graph),
            "network_hosts": network_hosts(it.graph),
            "job_kinds": sorted(
                {
                    str((n.get("config") or {}).get("kind"))
                    for n in it.graph.get("nodes") or []
                    if isinstance(n, dict) and n.get("type") == "job.submit"
                }
            ),
        }
    elif kind == "video_template":
        from pydantic import ValidationError

        from virelo.creative import timeline as tl

        try:
            t = tl.Timeline.model_validate(it.timeline)
            if tl.asset_ids(t):
                errors.append("Templates in packages may not point at files; use placeholders.")
            review = {"placeholders": tl.placeholders(t), "variables": tl.text_variables(t)}
        except ValidationError as e:
            errors.append(f"The timeline is invalid: {e.errors()[0].get('msg')}")
    elif kind == "brand_kit":
        from pydantic import ValidationError

        from virelo.creative.brand import BrandStyle, open_logo, validate_font

        try:
            BrandStyle.model_validate(it.style)
        except ValidationError as e:
            errors.append(f"The brand style is invalid: {e.errors()[0].get('msg')}")
        prefix = f"files/brand_kits/{key}/"
        for f in it.fonts:
            if not f.file.startswith(prefix) or f.file not in pkg.files:
                errors.append(f"Font file {f.file} is not in the package.")
                continue
            try:
                validate_font(pkg.files[f.file])
            except ValueError as e:
                errors.append(f"Font {f.family}: {e}")
        for attr in ("logo_light", "logo_dark", "intro", "outro"):
            path = getattr(it, attr)
            if path is None:
                continue
            if not path.startswith(prefix) or path not in pkg.files:
                errors.append(f"{attr} file {path} is not in the package.")
                continue
            if attr.startswith("logo"):
                try:
                    open_logo(pkg.files[path])
                except Exception:
                    errors.append(f"The {attr.replace('_', ' ')} is not a readable image.")
        if it.missing_files:
            warnings.append(f"Files the publisher did not include: {', '.join(it.missing_files)}.")
        review = {"fonts": len(it.fonts), "files_missing": it.missing_files}
    elif kind == "knowledge":
        prefix = f"files/knowledge/{key}/"
        for d in it.documents:
            if d.file and (not d.file.startswith(prefix) or d.file not in pkg.files):
                errors.append(f"Document file {d.file} is not in the package.")
        review = {
            "documents": len(it.documents),
            "web_pages": [d.url for d in it.documents if d.url][:20],
        }
    elif kind == "prompt_library":
        review = {"prompts": len(it.prompts)}
    elif kind == "studio_template":
        review = {"media": it.media}
    return errors, warnings, review


def _comparable(kind: str, it: Any, target: Any, ex: Existing) -> tuple[dict, dict]:
    """(existing, incoming) views for the diff."""
    if kind == "agent":
        return (
            _agent_config_view(ex.agent_configs.get(target.id, {}), target.name),
            _agent_config_view(it.model_dump(), it.name),
        )
    if kind == "automation":
        g_old = ex.automation_graphs.get(target.id, {})
        return (
            {"description": target.description, "steps": len(g_old.get("nodes") or []), "graph": g_old},
            {"description": it.description, "steps": len(it.graph.get("nodes") or []), "graph": it.graph},
        )
    if kind == "video_template":
        return (
            {"description": target.description, "preset": target.preset, "timeline": target.timeline},
            {"description": it.description, "preset": it.preset, "timeline": it.timeline},
        )
    if kind == "brand_kit":
        return ({"style": target.style}, {"style": it.style})
    if kind in ("studio_template", "prompt_library"):
        data = it.model_dump(exclude={"name", "slug", "description"})
        return (
            {"name": target.name, "description": target.description, **(target.data or {})},
            {"name": it.name, "description": it.description, **data},
        )
    if kind == "knowledge":
        return ({"description": target.description}, {"description": it.description})
    return {}, {}


async def signature_state(s, pkg: Package, ex: Existing) -> dict[str, Any]:
    from virelo.db.models_hub import HubPublisher

    check: SignatureCheck = verify(pkg.manifest_bytes, pkg.signature)
    out = check.public()
    trust = None
    name = check.publisher
    if check.status == "valid":
        pub = await s.get(HubPublisher, check.fingerprint)
        trust = pub.trust if pub else "new"
        if pub and pub.name:
            name = pub.name
    out["trust"] = trust
    out["publisher_name"] = name
    prev = ex.installed
    changed = False
    # An invalid signature is refused on its own; "signer changed" would only add noise there.
    if prev is not None and prev.signer_fingerprint and check.status != "invalid":
        changed = prev.signer_fingerprint != (check.fingerprint if check.status == "valid" else "")
    out["signer_changed"] = changed
    out["previous_fingerprint"] = prev.signer_fingerprint if prev is not None else ""
    out["verified"] = check.status == "valid" and trust in ("own", "trusted")
    return out


async def analyse(s, ws_id: uuid.UUID, pkg: Package, policy: HubPolicy) -> dict[str, Any]:
    """The import preview. `s` runs with the importing user's RLS."""
    m = pkg.manifest
    ex = await load_existing(s, ws_id, m.name)
    sig = await signature_state(s, pkg, ex)
    problems = policy_problems(
        policy,
        name=m.name,
        signature_status=sig["status"],
        trust=sig["trust"] if sig["trust"] != "new" else None,
    )
    if M.compare_versions(m.min_virelo_version, __version__) > 0:
        problems.append(f"This package needs Virelo {m.min_virelo_version} or newer (this is {__version__}).")
    installed = None
    is_update = False
    if ex.installed is not None:
        installed = {"version": ex.installed.version, "installed_at": _iso(ex.installed.installed_at)}
        is_update = True
    prev_targets = {
        ref(i.get("kind", ""), i.get("key", "")): i.get("target_id")
        for i in ((ex.installed.items if ex.installed is not None else None) or [])
    }
    items = []
    for c in m.contents:
        raw = pkg.items.get((c.kind, c.key))
        it, errs = M.validate_item(c.kind, raw)
        entry: dict[str, Any] = {
            "ref": ref(c.kind, c.key),
            "kind": c.kind,
            "kind_label": M.KIND_LABELS[c.kind],
            "key": c.key,
            "name": c.name,
            "errors": errs,
            "warnings": [],
            "review": {},
            "conflict": None,
            "diff": [],
        }
        if it is not None:
            e2, w2, review = _check_item(c.kind, it, pkg, c.key)
            entry["errors"] += e2
            entry["warnings"] += w2
            entry["review"] = review
            if c.kind == "automation":
                review["secrets_missing"] = [x for x in review.get("secrets", []) if x not in ex.secrets]
            target = ex.target(c.kind, it)
            if target is not None:
                before, after = _comparable(c.kind, it, target, ex)
                entry["conflict"] = {
                    "id": str(target.id),
                    "name": target.name,
                    "installed_by_this_package": prev_targets.get(entry["ref"]) == str(target.id),
                }
                entry["diff"] = _diff(before, after)
        if entry["errors"]:
            entry["status"] = "invalid"
            entry["default_action"] = "skip"
            entry["actions"] = ["skip"]
        elif entry["conflict"] is None:
            entry["status"] = "new"
            entry["default_action"] = "create"
            entry["actions"] = ["create", "skip"]
        else:
            entry["status"] = "unchanged" if not entry["diff"] else "conflict"
            mine = entry["conflict"]["installed_by_this_package"]
            entry["default_action"] = "skip" if not entry["diff"] else "replace" if mine else "rename"
            entry["actions"] = ["rename", "replace", "skip"]
        items.append(entry)
    perms = permissions_of(
        {
            (c.kind, c.key): pkg.items.get((c.kind, c.key))
            for c in m.contents
            if c.kind in ("agent", "automation")
        }
    )
    if not policy.allow_sensitive_tools and perms["sensitive_tools"]:
        perms["note"] = (
            "An administrator has disabled high-risk tools for imported agents; they will be removed."
        )
    return {
        "package": {
            "name": m.name,
            "version": m.version,
            "licence": m.licence,
            "author": m.author,
            "description": m.description,
            "homepage": m.homepage,
            "keywords": m.keywords,
            "kinds": m.kinds,
            "min_virelo_version": m.min_virelo_version,
            "created_at": m.created_at,
            "generator": m.generator,
            "sha256": pkg.sha256,
            "size": pkg.size,
        },
        "licence_warnings": M.licence_warnings(m.licence),
        "signature": sig,
        "policy": {"allowed": not problems, "problems": problems},
        "installed": installed,
        "is_update": is_update,
        "version_change": (
            M.compare_versions(m.version, ex.installed.version) if ex.installed is not None else None
        ),
        "items": items,
        "permissions": perms,
        "requires": {
            "acknowledge_unverified": not sig["verified"],
            "accept_signer_change": bool(sig["signer_changed"]),
        },
    }


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


# ---------------------------------------------------------------------------- apply


class ImportRefused(Exception):
    pass


@dataclass
class ApplyResult:
    items: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    secrets_to_fill: list[dict[str, Any]] = field(default_factory=list)
    document_ids: list[uuid.UUID] = field(default_factory=list)
    automation_ids: list[uuid.UUID] = field(default_factory=list)
    installed_id: uuid.UUID | None = None

    def public(self) -> dict[str, Any]:
        return {
            "items": self.items,
            "warnings": self.warnings,
            "secrets_to_fill": self.secrets_to_fill,
            "documents_indexing": len(self.document_ids),
        }


async def apply(
    s,
    *,
    ws_id: uuid.UUID,
    user_id: uuid.UUID,
    pkg: Package,
    policy: HubPolicy,
    decisions: ApplyIn,
    source_id: uuid.UUID | None = None,
) -> ApplyResult:
    """Import a package into a workspace, in the caller's transaction (the importing user's RLS). The
    analysis is recomputed here: nothing from an earlier preview is trusted."""
    from sqlalchemy.dialects.postgresql import insert

    from virelo.db.models_hub import HubInstalledPackage, HubPublisher

    analysis = await analyse(s, ws_id, pkg, policy)
    if not analysis["policy"]["allowed"]:
        raise ImportRefused(" ".join(analysis["policy"]["problems"]))
    if analysis["requires"]["accept_signer_change"] and not decisions.accept_signer_change:
        raise ImportRefused(
            "The package is signed by a different key than the installed version. Confirm the new signer."
        )
    if analysis["requires"]["acknowledge_unverified"] and not decisions.acknowledge_unverified:
        raise ImportRefused(
            "The package is not from a trusted publisher. Confirm that you want to import it."
        )
    for r in decisions.items:
        if r not in {i["ref"] for i in analysis["items"]}:
            raise ImportRefused(f"Unknown item {r}.")

    ex = await load_existing(s, ws_id, pkg.manifest.name)
    res = ApplyResult()
    ctx = _ApplyCtx(s=s, ws_id=ws_id, user_id=user_id, pkg=pkg, policy=policy, ex=ex, res=res)
    entries = {i["ref"]: i for i in analysis["items"]}
    # Knowledge first (agents refer to it), then everything else in manifest order.
    order = sorted(pkg.manifest.contents, key=lambda c: 0 if c.kind == "knowledge" else 1)
    for c in order:
        entry = entries[ref(c.kind, c.key)]
        d = decisions.items.get(entry["ref"], ItemDecision())
        action = d.action or entry["default_action"]
        if action not in entry["actions"]:
            raise ImportRefused(f"{entry['ref']}: '{action}' is not possible for this item.")
        if action == "skip":
            res.items.append({**_brief(entry), "action": "skip", "target_id": None})
            continue
        it, _ = M.validate_item(c.kind, pkg.items[(c.kind, c.key)])
        target = ex.target(c.kind, it) if action == "replace" else None
        target_id = await APPLIERS[c.kind](ctx, c.key, it, target, d)
        res.items.append({**_brief(entry), "action": action, "target_id": str(target_id)})

    sig = analysis["signature"]
    fp = sig["fingerprint"] if sig["status"] == "valid" else ""
    if fp and sig["trust"] == "new":
        await s.execute(
            insert(HubPublisher)
            .values(
                fingerprint=fp,
                public_key=sig["public_key"],
                name=(sig["publisher"] or "")[:200],
                trust="tofu",
                note="First seen when a package was imported",
                first_package=pkg.manifest.name,
                first_seen_by=user_id,
            )
            .on_conflict_do_nothing(index_elements=["fingerprint"])
        )
    m = pkg.manifest
    row = ex.installed
    installed_items = [
        {k: i[k] for k in ("kind", "key", "name", "target_id", "action")}
        for i in res.items
        if i["action"] != "skip"
    ]
    if row is None:
        row = HubInstalledPackage(workspace_id=ws_id, name=m.name, installed_by=user_id)
        s.add(row)
    else:
        prev = {ref(i["kind"], i["key"]): i for i in row.items or []}
        for i in installed_items:
            prev[ref(i["kind"], i["key"])] = i
        installed_items = list(prev.values())
        row.updated_at = func.now()
    row.version, row.licence, row.author, row.description = m.version, m.licence, m.author, m.description
    row.kinds = list(m.kinds)
    row.sha256 = pkg.sha256
    row.signer_fingerprint = fp
    row.signer_name = sig.get("publisher_name") or sig.get("publisher") or ""
    row.signature_status = sig["status"]
    row.source_id = source_id
    row.items = installed_items
    await s.flush()
    res.installed_id = row.id
    return res


def _brief(entry: dict[str, Any]) -> dict[str, Any]:
    return {"ref": entry["ref"], "kind": entry["kind"], "key": entry["key"], "name": entry["name"]}


@dataclass
class _ApplyCtx:
    s: Any
    ws_id: uuid.UUID
    user_id: uuid.UUID
    pkg: Package
    policy: HubPolicy
    ex: Existing
    res: ApplyResult
    knowledge_ids: dict[str, uuid.UUID] = field(default_factory=dict)

    @property
    def package(self) -> str:
        return self.pkg.manifest.name

    async def audit(self, action: str, target_type: str, target_id: Any, **details: Any) -> None:
        from virelo.services.audit import audit

        await audit(
            self.s,
            action,
            actor=self.user_id,
            target_type=target_type,
            target_id=target_id,
            workspace_id=self.ws_id,
            package=self.package,
            version=self.pkg.manifest.version,
            **details,
        )

    async def asset(self, path: str, provenance: dict[str, Any] | None = None):
        from virelo.services.assets import create_asset

        return await create_asset(
            self.s,
            workspace_id=self.ws_id,
            created_by=self.user_id,
            data=self.pkg.files[path],
            name=path.rsplit("/", 1)[-1],
            source="upload",
            provenance={
                "hub_package": self.package,
                "hub_version": self.pkg.manifest.version,
                "hub_sha256": self.pkg.sha256,
                "path": path,
                **(provenance or {}),
            },
        )


async def _apply_agent(ctx: _ApplyCtx, key: str, it: M.AgentItem, target: Any, d: ItemDecision) -> uuid.UUID:
    from virelo.agents import registry
    from virelo.agents.config import AgentConfig, check_slug
    from virelo.db.models_agents import Agent, AgentVersion

    known = [t for t in dict.fromkeys(it.tools) if t in registry.BY_NAME]
    confirmed = set(d.confirm_tools)
    granted, withheld = [], []
    for t in known:
        if tool_sensitive(t) and (t not in confirmed or not ctx.policy.allow_sensitive_tools):
            withheld.append(t)
        else:
            granted.append(t)
    if withheld:
        ctx.res.warnings.append(
            f"Agent {it.name}: high-risk tools not enabled (turn them on in the agent builder after review): "
            f"{', '.join(withheld)}."
        )
    approvals = [t for t in granted if t in it.approval_tools or tool_sensitive(t)]
    if isinstance(it.knowledge, list):
        kids: list[uuid.UUID] | None = [ctx.knowledge_ids[k] for k in it.knowledge if k in ctx.knowledge_ids]
    else:
        kids = None if it.knowledge == "all" else []
    cfg = AgentConfig(
        description=it.description,
        instructions=it.instructions,
        tools=granted,
        approval_tools=approvals,
        knowledge_collection_ids=kids,
        temperature=it.temperature,
        max_tokens=it.max_tokens,
    ).model_dump(mode="json")
    note = f"Installed from {ctx.package} {ctx.pkg.manifest.version}"[:300]
    if target is not None:
        target.current_version += 1
        target.name, target.avatar, target.color = it.name, it.avatar, it.color
        target.updated_at = func.now()
        ctx.s.add(
            AgentVersion(
                workspace_id=ctx.ws_id,
                agent_id=target.id,
                version=target.current_version,
                config=cfg,
                note=note,
                created_by=ctx.user_id,
            )
        )
        await ctx.s.flush()
        await ctx.audit(
            "agent.update", "agent", target.id, tools=granted, approval_tools=approvals, via="hub"
        )
        return target.id
    slug = it.slug if not check_slug(it.slug) else f"{it.slug}-agent"[:60]
    if check_slug(slug):
        slug = "imported-agent"
    slug = _unique(slug, set(ctx.ex.agents))
    a = Agent(
        workspace_id=ctx.ws_id,
        slug=slug,
        name=it.name,
        avatar=it.avatar,
        color=it.color,
        enabled=True,
        # Not offered to the supervisor until someone reviews the agent: its description would otherwise be
        # read by the supervisor in every conversation of the workspace.
        delegable=False,
        current_version=1,
        created_by=ctx.user_id,
    )
    ctx.s.add(a)
    await ctx.s.flush()
    ctx.ex.agents[slug] = a
    ctx.s.add(
        AgentVersion(
            workspace_id=ctx.ws_id, agent_id=a.id, version=1, config=cfg, note=note, created_by=ctx.user_id
        )
    )
    await ctx.s.flush()
    await ctx.audit("agent.create", "agent", a.id, tools=granted, approval_tools=approvals, via="hub")
    return a.id


async def _apply_automation(
    ctx: _ApplyCtx, key: str, it: M.AutomationItem, target: Any, d: ItemDecision
) -> uuid.UUID:
    from virelo.automation.limits import limits
    from virelo.db.models_automation import Automation, AutomationVersion

    graph, warns, _introduced = sanitise_graph(it.graph)
    ctx.res.warnings += [f"Automation {it.name}: {w}" for w in warns]
    hosts = {s.name: s.allowed_hosts for s in it.secrets}
    for name in secret_refs(graph):
        if name not in ctx.ex.secrets:
            ctx.res.secrets_to_fill.append(
                {"automation": it.name, "name": name, "allowed_hosts": hosts.get(name, [])}
            )
    note = f"Installed from {ctx.package} {ctx.pkg.manifest.version}"[:300]
    if target is not None:
        target.version += 1
        target.description = it.description
        target.enabled = False  # a replaced workflow must be reviewed and enabled again
        target.updated_at = func.now()
        ctx.s.add(
            AutomationVersion(
                workspace_id=ctx.ws_id,
                automation_id=target.id,
                version=target.version,
                graph=graph,
                note=note,
                created_by=ctx.user_id,
            )
        )
        await ctx.s.flush()
        ctx.res.automation_ids.append(target.id)
        await ctx.audit("automation.update", "automation", target.id, via="hub", enabled=False)
        return target.id
    count = await ctx.s.scalar(
        select(func.count()).select_from(Automation).where(Automation.workspace_id == ctx.ws_id)
    )
    if count >= limits().max_automations_per_workspace:
        raise ImportRefused("This workspace has reached its automation limit.")
    name = _unique_name(it.name, set(ctx.ex.automations), 200)
    a = Automation(
        workspace_id=ctx.ws_id,
        name=name,
        description=it.description,
        version=1,
        enabled=False,  # imported workflows always arrive disabled
        run_as=ctx.user_id,
        webhook_token_hint="",
        schedule_error="",
        created_by=ctx.user_id,
    )
    ctx.s.add(a)
    await ctx.s.flush()
    ctx.ex.automations[name] = a
    ctx.s.add(
        AutomationVersion(
            workspace_id=ctx.ws_id,
            automation_id=a.id,
            version=1,
            graph=graph,
            note=note,
            created_by=ctx.user_id,
        )
    )
    await ctx.s.flush()
    await ctx.audit("automation.create", "automation", a.id, via="hub", enabled=False)
    return a.id


async def _apply_video_template(
    ctx: _ApplyCtx, key: str, it: M.VideoTemplateItem, target: Any, d: ItemDecision
) -> uuid.UUID:
    from virelo.creative import timeline as tl
    from virelo.db.models_creative import VideoTemplate

    timeline = tl.Timeline.model_validate(it.timeline).model_dump(mode="json")
    if target is not None:
        target.description, target.preset, target.timeline = it.description, it.preset, timeline
        target.updated_at = func.now()
        await ctx.audit("video_template.update", "video_template", target.id, via="hub")
        return target.id
    name = _unique_name(it.name, set(ctx.ex.video_templates), 120)
    t = VideoTemplate(
        id=uuid.uuid4(),
        workspace_id=ctx.ws_id,
        name=name,
        description=it.description,
        preset=it.preset,
        timeline=timeline,
        created_by=ctx.user_id,
    )
    ctx.s.add(t)
    await ctx.s.flush()
    ctx.ex.video_templates[name] = t
    await ctx.audit("video_template.create", "video_template", t.id, via="hub")
    return t.id


async def _apply_brand_kit(
    ctx: _ApplyCtx, key: str, it: M.BrandKitItem, target: Any, d: ItemDecision
) -> uuid.UUID:
    from virelo.creative.brand import BrandStyle, FontRef, validate_font
    from virelo.db.models_creative import BrandKit
    from virelo.services.assets import create_asset

    style = BrandStyle.model_validate(it.style).model_dump(mode="json")
    fonts = []
    for f in it.fonts:
        font = validate_font(ctx.pkg.files[f.file])
        a = await create_asset(
            ctx.s,
            workspace_id=ctx.ws_id,
            created_by=ctx.user_id,
            data=font.data,
            name=f.file.rsplit("/", 1)[-1],
            source="upload",
            mime=f"font/{font.format}",
            provenance={"hub_package": ctx.package, "hub_version": ctx.pkg.manifest.version, "path": f.file},
            meta={"font_family": font.family, "font_style": font.style},
        )
        fonts.append(
            FontRef(asset_id=str(a.id), family=f.family, role=f.role, format=font.format).model_dump()
        )
    files: dict[str, uuid.UUID | None] = {}
    for attr in ("logo_light", "logo_dark", "intro", "outro"):
        path = getattr(it, attr)
        files[f"{attr}_asset_id"] = (await ctx.asset(path)).id if path else None
    if it.missing_files:
        ctx.res.warnings.append(
            f"Brand kit {it.name}: add these files yourself: {', '.join(it.missing_files)}."
        )
    if target is not None:
        from virelo.creative.service import delete_objects_on_commit, drop_unused_fonts, font_ids

        old_fonts = font_ids(target.fonts)
        target.style, target.fonts = style, fonts
        for k, v in files.items():
            setattr(target, k, v)
        target.updated_at = func.now()
        await ctx.s.flush()
        # The fonts the update replaced are not used by anything any more.
        delete_objects_on_commit(ctx.s, await drop_unused_fonts(ctx.s, ctx.ws_id, old_fonts))
        await ctx.audit("brand_kit.update", "brand_kit", target.id, via="hub")
        return target.id
    name = _unique_name(it.name, set(ctx.ex.brand_kits), 120)
    k = BrandKit(
        id=uuid.uuid4(),
        workspace_id=ctx.ws_id,
        name=name,
        is_default=not ctx.ex.brand_kits,
        style=style,
        fonts=fonts,
        created_by=ctx.user_id,
        **files,
    )
    ctx.s.add(k)
    await ctx.s.flush()
    ctx.ex.brand_kits[name] = k
    await ctx.audit("brand_kit.create", "brand_kit", k.id, via="hub")
    return k.id


async def _apply_library(ctx: _ApplyCtx, key: str, it: Any, target: Any, d: ItemDecision) -> uuid.UUID:
    from virelo.db.models_hub import HubLibraryItem

    kind = "studio_template" if isinstance(it, M.StudioTemplateItem) else "prompt_library"
    data = (
        {"media": it.media, "params": it.params}
        if kind == "studio_template"
        else {"prompts": [p.model_dump() for p in it.prompts]}
    )
    if target is not None:
        target.name, target.description, target.data = it.name, it.description, data
        target.package_name = ctx.package
        target.updated_at = func.now()
        await ctx.audit("hub.library_update", "hub_library_item", target.id, via="hub")
        return target.id
    slug = _unique(it.slug, {s for (k, s) in ctx.ex.library if k == kind})
    li = HubLibraryItem(
        workspace_id=ctx.ws_id,
        kind=kind,
        slug=slug,
        name=it.name,
        description=it.description,
        data=data,
        package_name=ctx.package,
        created_by=ctx.user_id,
    )
    ctx.s.add(li)
    await ctx.s.flush()
    ctx.ex.library[(kind, slug)] = li
    await ctx.audit("hub.library_create", "hub_library_item", li.id, via="hub")
    return li.id


async def _apply_knowledge(
    ctx: _ApplyCtx, key: str, it: M.KnowledgeItem, target: Any, d: ItemDecision
) -> uuid.UUID:
    from virelo.db.models import KnowledgeCollection, KnowledgeDocument

    if target is not None:  # "replace" for knowledge adds the documents to the existing collection
        col = target
    else:
        col = KnowledgeCollection(
            workspace_id=ctx.ws_id,
            name=_unique_name(it.name, set(ctx.ex.knowledge), 200),
            description=it.description,
            created_by=ctx.user_id,
        )
        ctx.s.add(col)
        await ctx.s.flush()
        ctx.ex.knowledge[col.name] = col
        await ctx.audit("knowledge.collection_create", "knowledge_collection", col.id, via="hub")
    ctx.knowledge_ids[key] = col.id
    for doc in it.documents:
        asset_id = None
        if doc.file:
            asset_id = (await ctx.asset(doc.file, {"knowledge_collection": str(col.id)})).id
        kd = KnowledgeDocument(
            workspace_id=ctx.ws_id,
            collection_id=col.id,
            asset_id=asset_id,
            source_url=doc.url or "",
            title=doc.title[:300],
            status="pending",
            meta={"hub_package": ctx.package},
            created_by=ctx.user_id,
        )
        ctx.s.add(kd)
        await ctx.s.flush()
        ctx.res.document_ids.append(kd.id)
    return col.id


APPLIERS = {
    "agent": _apply_agent,
    "automation": _apply_automation,
    "video_template": _apply_video_template,
    "brand_kit": _apply_brand_kit,
    "studio_template": _apply_library,
    "prompt_library": _apply_library,
    "knowledge": _apply_knowledge,
}
