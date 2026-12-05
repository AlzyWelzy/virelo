# SPDX-License-Identifier: AGPL-3.0-or-later
"""Guards of the admin console and the evaluation lab, checked on the assembled application (no services)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute

from virelo.api import deps as api_deps
from virelo.api.app import create_app
from virelo.jobs.base import KINDS


def _calls(dependant) -> set:
    out = {dependant.call}
    for d in dependant.dependencies:
        out |= _calls(d)
    return out


def _flatten(routes, prefix: str = "", inherited: frozenset = frozenset()):
    """(path, methods, dependency callables) of every API route, through included routers."""
    for r in routes:
        if isinstance(r, APIRoute):
            deps = inherited | _calls(r.dependant) | {d.dependency for d in r.dependencies}
            yield prefix + r.path, r.methods, deps
        elif hasattr(r, "original_router"):  # FastAPI's included-router wrapper
            ctx, router = r.include_context, r.original_router
            extra = {d.dependency for d in [*ctx.dependencies, *router.dependencies]}
            yield from _flatten(router.routes, prefix + ctx.prefix, inherited | extra)


@pytest.fixture(scope="module")
def routes() -> list[tuple[str, set, set]]:
    return list(_flatten(create_app().routes))


def test_every_admin_endpoint_requires_a_superadmin_with_mfa(routes):
    admin = [r for r in routes if r[0].startswith("/api/admin/")]
    assert len(admin) > 30
    missing = [f"{sorted(m)} {p}" for p, m, deps in admin if api_deps.superadmin not in deps]
    assert missing == []
    # The new endpoints are among them.
    paths = {p for p, _m, _d in admin}
    for p in (
        "/api/admin/jobs",
        "/api/admin/jobs/{job_id}/cancel",
        "/api/admin/usage",
        "/api/admin/usage.csv",
        "/api/admin/quotas/defaults",
        "/api/admin/quotas/users",
        "/api/admin/models/{model_id}/benchmark",
        "/api/admin/models/{model_id}/default",
        "/api/admin/models/runtime",
        "/api/admin/capacity/services",
    ):
        assert p in paths, p


def test_every_evaluation_endpoint_requires_a_signed_in_user(routes):
    evals = [r for r in routes if "/evals" in r[0]]
    assert len(evals) >= 18
    assert all(api_deps.current_principal in deps for _p, _m, deps in evals)


async def test_superadmin_dependency_refuses_without_mfa():
    user = SimpleNamespace(is_superadmin=True, totp_enabled=False)
    p = api_deps.Principal(user=user, session=None, via_api_key=True, has_passkey=False)
    with pytest.raises(HTTPException) as e:
        await api_deps.superadmin(p)
    assert e.value.status_code == 403 and e.value.detail["code"] == "mfa_setup_required"
    member = api_deps.Principal(user=SimpleNamespace(is_superadmin=False, totp_enabled=True), session=None)
    with pytest.raises(HTTPException) as e:
        await api_deps.superadmin(member)
    assert e.value.status_code == 403


def test_admin_and_eval_job_kinds_cannot_be_submitted_directly():
    # knowledge.ingest: started by adding or reindexing a document, which checks the document's workspace.
    for name in ("models.install", "models.benchmark", "eval.run", "knowledge.ingest"):
        assert KINDS[name].direct is False, name
    assert KINDS["image.generate"].direct is True


async def test_generic_jobs_endpoint_refuses_indirect_kinds(monkeypatch):
    from virelo.api.routers import jobs

    called = []

    async def fake_create_job(*a, **k):
        called.append(a)

    monkeypatch.setattr(jobs, "create_job", fake_create_job)
    p = SimpleNamespace(user=SimpleNamespace(id=uuid.uuid4(), is_superadmin=True))
    for kind in ("eval.run", "models.benchmark", "models.install"):
        with pytest.raises(HTTPException) as e:
            await jobs.submit(uuid.uuid4(), jobs.JobIn(kind=kind, input={}), p)
        assert e.value.status_code == 403
    assert called == []


def test_secrets_are_never_part_of_admin_outputs():
    """Admin job rows expose input/output/usage, never credentials: job inputs of our kinds hold ids only."""
    from virelo.jobs.handlers.evals import EvalRunIn
    from virelo.jobs.handlers.models_benchmark import BenchmarkIn

    for model in (EvalRunIn, BenchmarkIn):
        fields = set(model.model_fields)
        assert not fields & {"token", "secret", "password", "api_key"}, model
