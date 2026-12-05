# SPDX-License-Identifier: AGPL-3.0-or-later
"""external_ai.test: check a workspace's external provider (docs/EXTERNAL_PROVIDERS.md).

Lists the provider's models (so the owner can pick some) and, when a model is given or configured, sends one tiny
request ("reply OK") through Pydantic AI. The outcome is stored on the provider (status, error, listed models);
the key is decrypted only here, in the worker, and never stored in the job's input or output. Started by
POST /api/ai-providers/{id}/test, which checks the installation switch and the caller's role.
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from virelo.byok import catalog
from virelo.byok.errors import ExternalModelUnavailable, friendly
from virelo.byok.models import ExternalModelFailed, build_model
from virelo.byok.policy import current_policy
from virelo.byok.service import decrypt_key, list_models, probe, unavailable_reason
from virelo.db import db_session
from virelo.db.models_byok import ExternalAIModel, ExternalAIProvider
from virelo.jobs.base import JobContext, JobFailed, ending_job_workspace, job_kind
from virelo.services.assets import record_usage


class ProviderTestIn(BaseModel):
    provider_id: uuid.UUID
    model: str | None = Field(default=None, max_length=200)


async def _set_status(
    provider_id: uuid.UUID, status: str, error: str = "", models: list[str] | None = None
) -> None:
    values: dict = {"status": status, "last_error": error[:2000], "last_tested_at": func.now()}
    if models is not None:
        values["available_models"] = models
    async with db_session(is_admin=True) as s:
        await s.execute(
            update(ExternalAIProvider).where(ExternalAIProvider.id == provider_id).values(**values)
        )


async def _on_unsuccessful(inp: ProviderTestIn, status: str, error: str) -> None:
    async with db_session(is_admin=True) as s:
        await s.execute(
            update(ExternalAIProvider)
            .where(
                ExternalAIProvider.id == inp.provider_id,
                ExternalAIProvider.status == "testing",
                ExternalAIProvider.workspace_id == ending_job_workspace(),
            )
            .values(
                status="failed",
                last_error=(error or "The test did not finish.")[:2000],
                last_tested_at=func.now(),
            )
        )


@job_kind(
    "external_ai.test",
    queue="cpu-default",
    input_model=ProviderTestIn,
    timeout_s=180,
    max_attempts=1,
    about="Check an external AI provider's key: list its models and send one tiny request",
    on_unsuccessful=_on_unsuccessful,
    direct=False,
)
async def test_provider(ctx: JobContext, inp: ProviderTestIn) -> dict:
    if ctx.user_id is None:
        raise JobFailed("The user who started this test no longer exists.")
    policy = await current_policy()
    async with db_session(ctx.user_id) as s:  # as the user: another workspace's provider does not exist here
        p = await s.get(ExternalAIProvider, inp.provider_id)
        if p is None or p.workspace_id != ctx.workspace_id:
            raise JobFailed("The provider no longer exists.")
        reason = unavailable_reason(policy, p, None)
        model = inp.model or await s.scalar(
            select(ExternalAIModel.model)
            .where(ExternalAIModel.provider_id == p.id, ExternalAIModel.enabled.is_(True))
            .order_by(ExternalAIModel.created_at)
            .limit(1)
        )
        kind, name, base_url, key = p.kind, p.name, p.base_url, decrypt_key(p) if not reason else ""
    if reason:
        await _set_status(inp.provider_id, "failed", reason)
        raise JobFailed(reason)

    await ctx.progress(0.2, "Listing the provider's models")
    listed: list[str] | None = None
    errors: list[str] = []
    try:
        listed = await list_models(kind, key, base_url, private_hosts=policy.private_hosts)
    except ExternalModelUnavailable as e:
        errors.append(str(e))

    usage: dict[str, int] = {}
    if model:
        await ctx.progress(0.6, f"Sending a test request to {model}")
        try:
            usage = await probe(
                build_model(
                    kind,
                    model,
                    key=key,
                    base_url=base_url,
                    provider_label=name,
                    private_hosts=policy.private_hosts,
                )
            )
        except ExternalModelFailed as e:
            errors.append(str(e))
        except Exception as e:  # an unexpected answer shape, ...: still a clear, key-free sentence
            errors.append(friendly(e, name, key))
    # With a model, the tiny request decides; without one, whether the model list could be read.
    ok = bool(usage) if model else listed is not None
    error = " ".join(errors) if not ok else ""
    await _set_status(inp.provider_id, "ok" if ok else "failed", error, listed)
    tokens = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
    if tokens:
        async with db_session(is_admin=True) as s:
            await record_usage(
                s,
                workspace_id=ctx.workspace_id,
                user_id=ctx.user_id,
                kind="llm_tokens",
                quantity=tokens,
                unit="tokens",
                model=catalog.usage_label(kind, model or ""),
                job_id=ctx.job_id,
            )
    if not ok:
        raise JobFailed(error or "The test failed.")
    return {
        "status": "ok",
        "model": model or None,
        "listed_models": len(listed or []),
        "list_error": errors[0] if errors else "",
        "tokens": tokens,
    }
