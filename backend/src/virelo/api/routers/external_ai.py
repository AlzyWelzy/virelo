# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bring-your-own-key external AI providers (docs/EXTERNAL_PROVIDERS.md). Off by default.

Workspace owners and admins store a provider (its key only ever encrypted, never returned: responses show a
hint such as "…abcd"), test it, and choose which of its models the workspace offers. Members pick a model per
conversation; owners and admins set the workspace default. Every endpoint that configures or uses a provider
refuses while an administrator has not switched external providers on; reading, disabling and deleting keep
working so stored keys can always be removed.

Resources of workspaces the user is not a member of are 404, never 403.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from virelo.api.deps import Principal, client_ip, current_principal
from virelo.api.routers.workspaces import MANAGERS, WRITERS, my_role
from virelo.byok import catalog
from virelo.byok.errors import ExternalModelUnavailable
from virelo.byok.http import check_base_url
from virelo.byok.policy import ExternalAIPolicy, current_policy
from virelo.byok.service import (
    effective_for_conversation,
    encrypt_key,
    has_acknowledged,
    local_choice,
    resolve_model,
    unavailable_reason,
)
from virelo.config import get_settings
from virelo.db import db_session, xact_lock
from virelo.db.models import Conversation
from virelo.db.models_byok import (
    ExternalAIAcknowledgement,
    ExternalAIConversationModel,
    ExternalAIModel,
    ExternalAIProvider,
    ExternalAIWorkspaceSettings,
)
from virelo.services.audit import audit

router = APIRouter(tags=["external-ai"])

OFF = {
    "code": "external_ai_disabled",
    "message": "External AI providers are switched off on this installation. An administrator can switch them "
    "on in the admin console (External AI).",
}


def _iso(d: Any) -> str | None:
    return d.isoformat() if d else None


def kinds_out(policy: ExternalAIPolicy) -> list[dict]:
    return [
        {
            "kind": k.kind,
            "label": k.label,
            "about": k.about,
            "needs_base_url": k.needs_base_url,
            "key_required": k.key_required,
            "endpoint": k.endpoint or None,
            "allowed": policy.allows(k.kind),
        }
        for k in catalog.KINDS.values()
    ]


def model_out(m: ExternalAIModel, p: ExternalAIProvider, policy: ExternalAIPolicy) -> dict:
    reason = unavailable_reason(policy, p, m)
    return {
        "id": str(m.id),
        "provider_id": str(p.id),
        "provider": p.name,
        "kind": p.kind,
        "model": m.model,
        "label": m.label or m.model,
        "enabled": m.enabled,
        "available": not reason,
        "unavailable_reason": reason or None,
        "external": True,
    }


def provider_out(p: ExternalAIProvider, models: list[ExternalAIModel], policy: ExternalAIPolicy) -> dict:
    reason = unavailable_reason(policy, p, None)
    spec = catalog.KINDS.get(p.kind)
    return {
        "id": str(p.id),
        "workspace_id": str(p.workspace_id),
        "kind": p.kind,
        "kind_label": spec.label if spec else p.kind,
        "name": p.name,
        "base_url": p.base_url or None,
        "endpoint": p.base_url or (spec.endpoint if spec else None),
        # The key itself is never returned, only whether one is set and a hint to recognise it.
        "key_set": bool(p.key_enc),
        "key_hint": p.key_hint or None,
        "enabled": p.enabled,
        "status": p.status,
        "last_error": p.last_error or None,
        "last_tested_at": _iso(p.last_tested_at),
        "available_models": list(p.available_models or []),
        "usable": not reason,
        "unavailable_reason": reason or None,
        "models": [model_out(m, p, policy) for m in models],
        "created_at": _iso(p.created_at),
        "updated_at": _iso(p.updated_at),
    }


async def _manager(s, ws_id: uuid.UUID, p: Principal) -> None:
    if await my_role(s, ws_id, p.user.id) not in MANAGERS:
        raise HTTPException(403, "Only workspace owners and admins can manage AI providers.")


async def _provider(s, provider_id: uuid.UUID) -> ExternalAIProvider:
    pr = await s.get(ExternalAIProvider, provider_id)
    if pr is None:
        raise HTTPException(404, "Provider not found")
    return pr


async def _models_of(s, provider_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[ExternalAIModel]]:
    out: dict[uuid.UUID, list[ExternalAIModel]] = {pid: [] for pid in provider_ids}
    if not provider_ids:
        return out
    rows = await s.scalars(
        select(ExternalAIModel)
        .where(ExternalAIModel.provider_id.in_(provider_ids))
        .order_by(ExternalAIModel.created_at)
    )
    for m in rows:
        out.setdefault(m.provider_id, []).append(m)
    return out


def _require_on(policy: ExternalAIPolicy, kind: str | None = None) -> None:
    if not policy.enabled:
        raise HTTPException(409, OFF)
    if kind is not None and kind not in policy.allowed_kinds:
        label = catalog.KINDS[kind].label if kind in catalog.KINDS else kind
        raise HTTPException(
            409,
            {
                "code": "external_ai_kind_not_allowed",
                "message": f"An administrator does not allow {label} providers on this installation.",
            },
        )


# ---------------------------------------------------------------------------- the switch, as users see it


@router.get("/external-ai/status")
async def status(p: Principal = Depends(current_principal)) -> dict:
    policy = await current_policy()
    async with db_session(p.user.id) as s:
        acked = await has_acknowledged(s, p.user.id)
    return {
        "enabled": policy.enabled,
        "allowed_kinds": list(policy.allowed_kinds) if policy.enabled else [],
        "kinds": kinds_out(policy),
        "acknowledged": acked,
        "local_model": get_settings().llm_model,
    }


@router.post("/external-ai/acknowledge")
async def acknowledge(request: Request, p: Principal = Depends(current_principal)) -> dict:
    """The user's one-time acknowledgement that messages to an external model leave this server."""
    async with db_session(p.user.id) as s:
        await xact_lock(s, f"external-ai-ack:{p.user.id}")  # a double click inserted twice: a 500
        if not await has_acknowledged(s, p.user.id):
            s.add(ExternalAIAcknowledgement(user_id=p.user.id))
            await audit(s, "external_ai.acknowledge", actor=p.user.id, target_type="user", target_id=p.user.id,
                        ip=client_ip(request))  # fmt: skip
    return {"acknowledged": True}


# ---------------------------------------------------------------------------- providers


@router.get("/workspaces/{ws_id}/ai-providers")
async def list_providers(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    policy = await current_policy()
    async with db_session(p.user.id) as s:
        role = await my_role(s, ws_id, p.user.id)
        providers = (
            await s.scalars(
                select(ExternalAIProvider)
                .where(ExternalAIProvider.workspace_id == ws_id)
                .order_by(ExternalAIProvider.created_at)
            )
        ).all()
        models = await _models_of(s, [x.id for x in providers])
        ws = await s.get(ExternalAIWorkspaceSettings, ws_id)
    return {
        "enabled": policy.enabled,
        "can_manage": role in MANAGERS,
        "kinds": kinds_out(policy),
        "default_model_id": str(ws.default_model_id) if ws and ws.default_model_id else None,
        "providers": [provider_out(x, models.get(x.id, []), policy) for x in providers],
    }


class ProviderIn(BaseModel):
    kind: Literal["openai_compatible", "openai", "anthropic", "google", "mistral", "openrouter"]
    name: str = Field(min_length=1, max_length=100)
    base_url: str | None = Field(default=None, max_length=500)
    # Write-only. Never returned, never logged.
    api_key: str | None = Field(default=None, max_length=4000)
    models: list[str] = Field(default_factory=list, max_length=50)


def _clean_key(key: str | None) -> str:
    k = (key or "").strip()
    if any(c.isspace() for c in k):
        raise HTTPException(422, "The API key must not contain spaces or line breaks.")
    return k


def _clean_model(kind: str, name: str) -> str:
    try:
        return catalog.check_model_name(kind, name)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@router.post("/workspaces/{ws_id}/ai-providers", status_code=201)
async def create_provider(
    ws_id: uuid.UUID, body: ProviderIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    policy = await current_policy()
    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p)
    _require_on(policy, body.kind)
    spec = catalog.KINDS[body.kind]
    key = _clean_key(body.api_key)
    if spec.key_required and not key:
        raise HTTPException(422, f"{spec.label} needs an API key.")
    base_url = ""
    if spec.needs_base_url:
        if not (body.base_url or "").strip():
            raise HTTPException(
                422, "Enter the server's base URL, for example https://models.example.org/v1."
            )
        try:
            base_url = await check_base_url(body.base_url or "", policy.private_hosts)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    elif body.base_url:
        raise HTTPException(
            422, f"{spec.label} uses its own endpoint; a base URL is only for OpenAI-compatible servers."
        )
    names = list(dict.fromkeys(_clean_model(body.kind, m) for m in body.models))
    pid = uuid.uuid4()
    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p)
        pr = ExternalAIProvider(
            id=pid,
            workspace_id=ws_id,
            kind=body.kind,
            name=" ".join(body.name.split()),
            base_url=base_url,
            key_enc=encrypt_key(ws_id, pid, key) if key else None,
            key_hint=catalog.key_hint(key),
            enabled=True,
            status="untested",
            last_error="",
            available_models=[],
            created_by=p.user.id,
        )
        s.add(pr)
        try:
            await s.flush()
        except IntegrityError as e:
            raise HTTPException(409, "A provider with this name already exists in the workspace.") from e
        for n in names:
            s.add(
                ExternalAIModel(workspace_id=ws_id, provider_id=pid, model=n, label="", created_by=p.user.id)
            )
        await audit(s, "external_ai.provider_create", actor=p.user.id, target_type="ext_ai_provider", target_id=pid,
                    workspace_id=ws_id, ip=client_ip(request), kind=body.kind, name=pr.name,
                    base_url=base_url or None, key_set=bool(key), models=names)  # fmt: skip
        await s.flush()
        await s.refresh(pr)
        models = (await _models_of(s, [pid]))[pid]
        return provider_out(pr, models, policy)


class ProviderPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str | None = Field(default=None, max_length=500)
    # Write-only. A new key replaces the stored one; "" removes it (only for OpenAI-compatible servers).
    api_key: str | None = Field(default=None, max_length=4000)
    enabled: bool | None = None


@router.patch("/ai-providers/{provider_id}")
async def update_provider(
    provider_id: uuid.UUID, body: ProviderPatch, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    policy = await current_policy()
    async with db_session(p.user.id) as s:
        pr = await _provider(s, provider_id)
        await _manager(s, pr.workspace_id, p)
        kind, ws_id = pr.kind, pr.workspace_id
    spec = catalog.KINDS[kind]
    # Renaming and switching off always work; anything that points the provider elsewhere or stores a key
    # needs the feature to be on.
    if body.base_url is not None or body.api_key is not None or body.enabled:
        _require_on(policy, kind)
    base_url = None
    if body.base_url is not None:
        if not spec.needs_base_url:
            raise HTTPException(422, f"{spec.label} uses its own endpoint.")
        try:
            base_url = await check_base_url(body.base_url, policy.private_hosts)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    key = _clean_key(body.api_key) if body.api_key is not None else None
    if key == "" and spec.key_required:
        raise HTTPException(422, f"{spec.label} needs an API key; enter a new one or delete the provider.")
    changed: list[str] = []
    async with db_session(p.user.id) as s:
        pr = await _provider(s, provider_id)
        await _manager(s, pr.workspace_id, p)
        if body.name is not None:
            pr.name = " ".join(body.name.split())
            changed.append("name")
        if base_url is not None and base_url != pr.base_url:
            pr.base_url = base_url
            changed.append("base_url")
        if key is not None:
            pr.key_enc = encrypt_key(ws_id, pr.id, key) if key else None
            pr.key_hint = catalog.key_hint(key)
            changed.append("api_key")
        if body.enabled is not None:
            pr.enabled = body.enabled
            changed.append("enabled")
        if {"base_url", "api_key"} & set(changed):
            pr.status, pr.last_error = "untested", ""
        pr.updated_at = func.now()
        try:
            await s.flush()
        except IntegrityError as e:
            raise HTTPException(409, "A provider with this name already exists in the workspace.") from e
        await audit(s, "external_ai.provider_update", actor=p.user.id, target_type="ext_ai_provider",
                    target_id=pr.id, workspace_id=ws_id, ip=client_ip(request), fields=changed,
                    enabled=pr.enabled)  # fmt: skip
        await s.refresh(pr)
        models = (await _models_of(s, [pr.id]))[pr.id]
        return provider_out(pr, models, policy)


@router.delete("/ai-providers/{provider_id}", status_code=204)
async def delete_provider(
    provider_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    async with db_session(p.user.id) as s:
        pr = await _provider(s, provider_id)
        await _manager(s, pr.workspace_id, p)
        await audit(s, "external_ai.provider_delete", actor=p.user.id, target_type="ext_ai_provider",
                    target_id=pr.id, workspace_id=pr.workspace_id, ip=client_ip(request), kind=pr.kind,
                    name=pr.name)  # fmt: skip
        await s.delete(pr)


class TestIn(BaseModel):
    model: str | None = Field(default=None, max_length=200)


@router.post("/ai-providers/{provider_id}/test", status_code=202)
async def test_provider(
    provider_id: uuid.UUID, body: TestIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """Check the key in the background (job `external_ai.test`): list models, send one tiny request."""
    from virelo.jobs.service import create_job, job_out

    policy = await current_policy()
    async with db_session(p.user.id) as s:
        pr = await _provider(s, provider_id)
        await _manager(s, pr.workspace_id, p)
        _require_on(policy, pr.kind)
        reason = unavailable_reason(policy, pr, None)
        if reason:
            raise HTTPException(409, reason)
        ws_id, kind = pr.workspace_id, pr.kind
    model = _clean_model(kind, body.model) if body.model else None
    job = await create_job(
        p.user, ws_id, "external_ai.test", {"provider_id": str(provider_id), "model": model}
    )
    async with db_session(p.user.id) as s:
        pr = await _provider(s, provider_id)
        pr.status, pr.last_error = "testing", ""
        await audit(s, "external_ai.provider_test", actor=p.user.id, target_type="ext_ai_provider",
                    target_id=pr.id, workspace_id=ws_id, ip=client_ip(request), model=model)  # fmt: skip
        await s.flush()
        models = (await _models_of(s, [pr.id]))[pr.id]
        return {"job": job_out(job), "provider": provider_out(pr, models, policy)}


# ---------------------------------------------------------------------------- models


class ModelIn(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    label: str = Field(default="", max_length=200)


@router.post("/ai-providers/{provider_id}/models", status_code=201)
async def add_model(
    provider_id: uuid.UUID, body: ModelIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    policy = await current_policy()
    async with db_session(p.user.id) as s:
        pr = await _provider(s, provider_id)
        await _manager(s, pr.workspace_id, p)
        _require_on(policy, pr.kind)
        name = _clean_model(pr.kind, body.model)
        m = ExternalAIModel(
            workspace_id=pr.workspace_id,
            provider_id=pr.id,
            model=name,
            label=" ".join(body.label.split()),
            created_by=p.user.id,
        )
        s.add(m)
        try:
            await s.flush()
        except IntegrityError as e:
            raise HTTPException(409, f"{name} is already configured for {pr.name}.") from e
        await audit(s, "external_ai.model_add", actor=p.user.id, target_type="ext_ai_model", target_id=m.id,
                    workspace_id=pr.workspace_id, ip=client_ip(request), provider=pr.name, model=name)  # fmt: skip
        await s.refresh(m)
        return model_out(m, pr, policy)


class ModelPatch(BaseModel):
    label: str | None = Field(default=None, max_length=200)
    enabled: bool | None = None


async def _model(s, model_id: uuid.UUID) -> tuple[ExternalAIModel, ExternalAIProvider]:
    m = await s.get(ExternalAIModel, model_id)
    pr = await s.get(ExternalAIProvider, m.provider_id) if m else None
    if m is None or pr is None:
        raise HTTPException(404, "Model not found")
    return m, pr


@router.patch("/ai-models/{model_id}")
async def update_model(
    model_id: uuid.UUID, body: ModelPatch, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    policy = await current_policy()
    async with db_session(p.user.id) as s:
        m, pr = await _model(s, model_id)
        await _manager(s, m.workspace_id, p)
        if body.label is not None:
            m.label = " ".join(body.label.split())
        if body.enabled is not None:
            m.enabled = body.enabled
        await audit(s, "external_ai.model_update", actor=p.user.id, target_type="ext_ai_model", target_id=m.id,
                    workspace_id=m.workspace_id, ip=client_ip(request), enabled=m.enabled)  # fmt: skip
        return model_out(m, pr, policy)


@router.delete("/ai-models/{model_id}", status_code=204)
async def delete_model(
    model_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    async with db_session(p.user.id) as s:
        m, pr = await _model(s, model_id)
        await _manager(s, m.workspace_id, p)
        await audit(s, "external_ai.model_delete", actor=p.user.id, target_type="ext_ai_model", target_id=m.id,
                    workspace_id=m.workspace_id, ip=client_ip(request), provider=pr.name, model=m.model)  # fmt: skip
        await s.delete(m)


@router.get("/workspaces/{ws_id}/ai-models")
async def workspace_models(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    """Every model the workspace offers, for model pickers (chat, agents, evaluations). The local model is the
    default everywhere; external models are marked `external` and say whether they can be used right now."""
    policy = await current_policy()
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = (
            await s.execute(
                select(ExternalAIModel, ExternalAIProvider)
                .join(
                    ExternalAIProvider,
                    (ExternalAIProvider.id == ExternalAIModel.provider_id)
                    & (ExternalAIProvider.workspace_id == ExternalAIModel.workspace_id),
                )
                .where(ExternalAIModel.workspace_id == ws_id)
                .order_by(ExternalAIProvider.name, ExternalAIModel.created_at)
            )
        ).all()
        ws = await s.get(ExternalAIWorkspaceSettings, ws_id)
        acked = await has_acknowledged(s, p.user.id)
    return {
        "enabled": policy.enabled,
        "acknowledged": acked,
        "local": {**local_choice().as_dict(), "id": None},
        "default_model_id": str(ws.default_model_id) if ws and ws.default_model_id else None,
        "models": [model_out(m, pr, policy) for m, pr in rows],
    }


class WorkspaceSettingsIn(BaseModel):
    default_model_id: uuid.UUID | None = None


@router.put("/workspaces/{ws_id}/ai-settings")
async def set_workspace_default(
    ws_id: uuid.UUID, body: WorkspaceSettingsIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p)
        if body.default_model_id is not None:
            try:
                await resolve_model(s, ws_id, body.default_model_id, source="workspace")
            except ExternalModelUnavailable as e:
                raise HTTPException(409, str(e)) from e
        await xact_lock(s, f"external-ai-ws-settings:{ws_id}")
        row = await s.get(ExternalAIWorkspaceSettings, ws_id)
        if row is None:
            row = ExternalAIWorkspaceSettings(workspace_id=ws_id)
            s.add(row)
        row.default_model_id = body.default_model_id
        row.updated_by = p.user.id
        row.updated_at = func.now()
        await audit(s, "external_ai.workspace_default", actor=p.user.id, target_type="workspace", target_id=ws_id,
                    workspace_id=ws_id, ip=client_ip(request),
                    model_id=str(body.default_model_id) if body.default_model_id else None)  # fmt: skip
    return {"default_model_id": str(body.default_model_id) if body.default_model_id else None}


# ---------------------------------------------------------------------------- per conversation


async def _conversation(s, conv_id: uuid.UUID) -> Conversation:
    c = await s.get(Conversation, conv_id)
    if c is None:
        raise HTTPException(404, "Conversation not found")
    return c


async def _conversation_out(s, c: Conversation) -> dict:
    row = await s.get(ExternalAIConversationModel, c.id)
    selection = "default" if row is None else ("local" if row.model_id is None else str(row.model_id))
    try:
        choice, error = (await effective_for_conversation(s, c)).as_dict(), None
    except ExternalModelUnavailable as e:
        choice, error = None, str(e)
    return {"selection": selection, "effective": choice, "error": error}


@router.get("/conversations/{conv_id}/model")
async def get_conversation_model(conv_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        c = await _conversation(s, conv_id)
        return await _conversation_out(s, c)


class ConversationModelIn(BaseModel):
    # "default": the workspace default (or the conversation's agent's model); "local": the installation's local
    # model; otherwise the id of one of the workspace's external models.
    model: str = Field(min_length=1, max_length=40)


@router.put("/conversations/{conv_id}/model")
async def set_conversation_model(
    conv_id: uuid.UUID, body: ConversationModelIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        c = await _conversation(s, conv_id)
        if await my_role(s, c.workspace_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can't change the conversation's model.")
        model_id: uuid.UUID | None = None
        if body.model not in ("default", "local"):
            try:
                model_id = uuid.UUID(body.model)
            except ValueError as e:
                raise HTTPException(422, "Choose 'default', 'local' or a model id.") from e
            try:
                await resolve_model(s, c.workspace_id, model_id, source="conversation")
            except ExternalModelUnavailable as e:
                raise HTTPException(409, str(e)) from e
        await xact_lock(s, f"external-ai-conv-model:{c.id}")
        row = await s.get(ExternalAIConversationModel, c.id)
        if body.model == "default":
            if row is not None:
                await s.delete(row)
        else:
            if row is None:
                row = ExternalAIConversationModel(conversation_id=c.id, workspace_id=c.workspace_id)
                s.add(row)
            row.model_id, row.updated_by, row.updated_at = model_id, p.user.id, func.now()
        await s.flush()
        if model_id is not None:
            await audit(s, "external_ai.conversation_model", actor=p.user.id, target_type="conversation",
                        target_id=c.id, workspace_id=c.workspace_id, ip=client_ip(request),
                        model_id=str(model_id))  # fmt: skip
        return await _conversation_out(s, c)
