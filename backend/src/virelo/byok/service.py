# SPDX-License-Identifier: AGPL-3.0-or-later
"""Database side of external providers: which model a run uses, whether it may, and the key for the request.

Everything reads as the acting user (row-level security), so a provider or model of another workspace simply
does not exist here. The installation switch is read in the administrator context (system settings).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import httpx2
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from virelo.byok import catalog
from virelo.byok.errors import ExternalModelUnavailable, friendly
from virelo.byok.http import make_client
from virelo.byok.models import ExternalModel, build_model
from virelo.byok.policy import ExternalAIPolicy, current_policy
from virelo.config import get_settings
from virelo.db.models_byok import (
    ExternalAIAcknowledgement,
    ExternalAIConversationModel,
    ExternalAIModel,
    ExternalAIProvider,
    ExternalAIWorkspaceSettings,
)
from virelo.security import crypto

MAX_LISTED_MODELS = 500


@dataclass
class Choice:
    """The model a run uses. `ref` is empty for the local model."""

    ref: str = ""
    label: str = ""
    usage_label: str = ""
    model_id: str = ""
    kind: str = ""
    provider: str = ""
    model: str = ""
    # chat: conversation | agent | workspace | local. A workspace default that cannot be used falls back to the
    # local model (fallback_reason says why); an explicit choice that cannot be used is refused instead.
    source: str = "local"
    fallback_reason: str = ""

    @property
    def external(self) -> bool:
        return bool(self.ref)

    def as_dict(self) -> dict[str, Any]:
        return {
            "external": self.external,
            "model_id": self.model_id or None,
            "label": self.label,
            "kind": self.kind or None,
            "provider": self.provider or None,
            "model": self.model or get_settings().llm_model,
            "source": self.source,
            "fallback_reason": self.fallback_reason or None,
        }


def local_choice(source: str = "local", fallback_reason: str = "") -> Choice:
    name = get_settings().llm_model
    return Choice(
        label=f"Local model ({name})", usage_label=name, source=source, fallback_reason=fallback_reason
    )


def display_label(m: ExternalAIModel, p: ExternalAIProvider) -> str:
    return f"{m.label or m.model} ({p.name})"


def unavailable_reason(policy: ExternalAIPolicy, p: ExternalAIProvider, m: ExternalAIModel | None) -> str:
    """Why this provider (and model) cannot be used right now, or "" if it can."""
    spec = catalog.KINDS.get(p.kind)
    if not policy.enabled:
        return "External AI providers are switched off on this installation."
    if spec is None or p.kind not in policy.allowed_kinds:
        return f"An administrator does not allow {spec.label if spec else p.kind} providers on this installation."
    if not p.enabled:
        return f"The provider {p.name} is disabled in this workspace."
    if spec.key_required and not p.key_enc:
        return f"The provider {p.name} has no API key."
    if m is not None and not m.enabled:
        return f"The model {m.label or m.model} is disabled in this workspace."
    return ""


async def model_with_provider(
    s: AsyncSession, model_id: uuid.UUID | str
) -> tuple[ExternalAIModel, ExternalAIProvider] | None:
    try:
        mid = uuid.UUID(str(model_id))
    except ValueError:
        return None
    row = (
        await s.execute(
            select(ExternalAIModel, ExternalAIProvider)
            .join(
                ExternalAIProvider,
                (ExternalAIProvider.id == ExternalAIModel.provider_id)
                & (ExternalAIProvider.workspace_id == ExternalAIModel.workspace_id),
            )
            .where(ExternalAIModel.id == mid)
        )
    ).first()
    return (row[0], row[1]) if row else None


def choice_for(m: ExternalAIModel, p: ExternalAIProvider, source: str) -> Choice:
    return Choice(
        ref=catalog.make_ref(p.kind, p.id, m.model),
        label=display_label(m, p),
        usage_label=catalog.usage_label(p.kind, m.model),
        model_id=str(m.id),
        kind=p.kind,
        provider=p.name,
        model=m.model,
        source=source,
    )


async def resolve_model(
    s: AsyncSession, workspace_id: uuid.UUID, model_id: uuid.UUID | str, *, source: str, policy=None
) -> Choice:
    """The choice for a workspace model, or ExternalModelUnavailable with a clear reason."""
    found = await model_with_provider(s, model_id)
    if found is None or found[0].workspace_id != workspace_id:
        raise ExternalModelUnavailable("That model is not configured in this workspace.")
    m, p = found
    reason = unavailable_reason(policy or await current_policy(), p, m)
    if reason:
        raise ExternalModelUnavailable(reason)
    return choice_for(m, p, source)


async def agent_model_id(s: AsyncSession, conversation_id: uuid.UUID) -> str | None:
    """The model configured on the custom agent the conversation is bound to, if any."""
    from virelo.db.models_agents import Agent, AgentVersion, ConversationAgent

    bound = await s.get(ConversationAgent, conversation_id)
    if bound is None:
        return None
    cfg = await s.scalar(
        select(AgentVersion.config)
        .join(Agent, (Agent.id == AgentVersion.agent_id) & (AgentVersion.version == Agent.current_version))
        .where(Agent.id == bound.agent_id)
    )
    value = (cfg or {}).get("model_id")
    return str(value) if value else None


async def effective_for_conversation(s: AsyncSession, conv: Any) -> Choice:
    """The model the next answer in `conv` uses, in order: the conversation's own choice, the bound custom
    agent's model, the workspace default, the local model. An explicit choice (conversation or agent) that
    cannot be used raises ExternalModelUnavailable; an unusable workspace default falls back to local."""
    policy = await current_policy()
    row = await s.get(ExternalAIConversationModel, conv.id)
    if row is not None:
        if row.model_id is None:
            return local_choice("conversation")
        return await resolve_model(s, conv.workspace_id, row.model_id, source="conversation", policy=policy)
    agent_mid = await agent_model_id(s, conv.id)
    if agent_mid:
        try:
            return await resolve_model(s, conv.workspace_id, agent_mid, source="agent", policy=policy)
        except ExternalModelUnavailable as e:
            raise ExternalModelUnavailable(f"This conversation's agent uses an external model: {e}") from e
    ws = await s.get(ExternalAIWorkspaceSettings, conv.workspace_id)
    if ws is not None and ws.default_model_id is not None:
        try:
            return await resolve_model(
                s, conv.workspace_id, ws.default_model_id, source="workspace", policy=policy
            )
        except ExternalModelUnavailable as e:
            return local_choice("local", f"The workspace default model is not available: {e}")
    return local_choice()


async def has_acknowledged(s: AsyncSession, user_id: uuid.UUID) -> bool:
    return await s.get(ExternalAIAcknowledgement, user_id) is not None


# ---------------------------------------------------------------------------- keys


def encrypt_key(workspace_id: uuid.UUID, provider_id: uuid.UUID, key: str) -> bytes:
    return crypto.encrypt(key, catalog.key_purpose(workspace_id, provider_id))


def decrypt_key(p: ExternalAIProvider) -> str:
    if not p.key_enc:
        return ""
    return crypto.decrypt_str(p.key_enc, catalog.key_purpose(p.workspace_id, p.id))


async def open_model(user_id: str, workspace_id: str, ref: str) -> ExternalModel:
    """Build the real model for a request, as the run's user: re-checks the switch, the provider and the model
    (an administrator may have switched external providers off since the run started), then decrypts the key.
    Raises ExternalModelUnavailable with a clear reason."""
    from virelo.db import db_session

    r = catalog.parse_ref(ref)
    policy = await current_policy()
    async with db_session(uuid.UUID(user_id)) as s:
        p = await s.get(ExternalAIProvider, r.provider_id)
        if p is None or str(p.workspace_id) != str(workspace_id) or p.kind != r.kind:
            raise ExternalModelUnavailable("The external provider of this model no longer exists.")
        m = await s.scalar(
            select(ExternalAIModel).where(
                ExternalAIModel.provider_id == p.id, ExternalAIModel.model == r.model
            )
        )
        if m is None:
            raise ExternalModelUnavailable(f"The model {r.model} is no longer configured for {p.name}.")
        reason = unavailable_reason(policy, p, m)
        if reason:
            raise ExternalModelUnavailable(reason)
        key = decrypt_key(p)
        kind, base_url, name = p.kind, p.base_url, p.name
    return build_model(
        kind, r.model, key=key, base_url=base_url, provider_label=name, private_hosts=policy.private_hosts
    )


# ---------------------------------------------------------------------------- testing a provider


def _list_request(kind: str, key: str, base_url: str) -> tuple[str, dict[str, str]]:
    spec = catalog.KINDS[kind]
    if kind == "anthropic":
        return f"{spec.endpoint}/v1/models?limit=1000", {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if kind == "google":
        return f"{spec.endpoint}/v1beta/models?pageSize=1000", {"x-goog-api-key": key}
    if kind == "mistral":
        return f"{spec.endpoint}/v1/models", {"Authorization": f"Bearer {key}"}
    root = base_url if kind == "openai_compatible" else spec.endpoint
    return f"{root}/models", ({"Authorization": f"Bearer {key}"} if key else {})


def _model_names(kind: str, data: Any) -> list[str]:
    names: list[str] = []
    if kind == "google":
        for m in (data or {}).get("models") or []:
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" in methods:
                names.append(str(m.get("name", "")).removeprefix("models/"))
    else:
        rows = (data or {}).get("data") if isinstance(data, dict) else data
        for m in rows or []:
            if isinstance(m, dict) and m.get("id"):
                names.append(str(m["id"]))
    return sorted({n for n in names if n and len(n) <= 200})[:MAX_LISTED_MODELS]


async def list_models(
    kind: str,
    key: str,
    base_url: str = "",
    *,
    private_hosts: frozenset[str] = frozenset(),
    transport: httpx2.AsyncBaseTransport | None = None,
) -> list[str]:
    """The provider's own model list. Raises ExternalModelUnavailable with a clear, key-free message."""
    url, headers = _list_request(kind, key, base_url)
    hosts = private_hosts if kind == "openai_compatible" else frozenset()
    label = catalog.KINDS[kind].label
    try:
        async with make_client(hosts, transport=transport, timeout=httpx2.Timeout(30.0, connect=10.0)) as c:
            r = await c.get(url, headers=headers)
    except httpx2.HTTPError as e:
        raise ExternalModelUnavailable(friendly(e, label, key)) from None
    if r.status_code in (401, 403):
        raise ExternalModelUnavailable(f"{label} rejected the API key (HTTP {r.status_code}).")
    if r.status_code == 429:
        raise ExternalModelUnavailable(f"{label} is rate-limiting requests (HTTP 429). Try again later.")
    if r.status_code >= 400:
        raise ExternalModelUnavailable(f"{label} returned HTTP {r.status_code} for the model list.")
    try:
        return _model_names(kind, r.json())
    except ValueError:
        raise ExternalModelUnavailable(f"{label} did not return a model list.") from None


async def probe(model: ExternalModel) -> dict[str, int]:
    """A tiny request ("reply OK") through Pydantic AI, to prove the key and model work. Returns token usage."""
    from pydantic_ai import Agent

    agent = Agent(model, instructions="Reply with the single word OK.")
    async with model:
        result = await agent.run("Say OK.", model_settings={"max_tokens": 32, "temperature": 0})
    u = result.usage
    return {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens}
