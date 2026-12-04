# SPDX-License-Identifier: AGPL-3.0-or-later
"""Administration of sign-in providers (generic OIDC, Google, Microsoft Entra, GitHub).

Superadmin with MFA only; every change is audited. Providers are off by default. The client secret is
stored encrypted and is never returned: responses only say whether one is set.

Two settings decide how much a provider's email address is believed:
- `match_by_email`: a verified address signs in to an existing account with that address. Default on
  for Google and GitHub (they verify addresses), off for generic OIDC and Microsoft.
- `trust_email`: treat addresses as verified without an `email_verified` claim. Refused unless one
  organisation controls every account: generic OIDC, or Microsoft with a specific tenant (not common /
  organizations / consumers, where any tenant's administrator can put any address in a token).
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from virelo.api.deps import Principal, client_ip, superadmin
from virelo.api.routers.sso import SLUG_RE, is_usable, provider_secret_purpose, redirect_uri, to_config
from virelo.db import db_session
from virelo.db.models_auth import IdentityProvider, ProviderKind, UserIdentity
from virelo.security import crypto, oidc
from virelo.services.audit import audit

router = APIRouter(prefix="/admin/identity-providers", tags=["admin"], dependencies=[Depends(superadmin)])

Kind = Literal["oidc", "google", "microsoft", "github"]
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
TENANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,99}$")


def _domains(v: list[str] | None) -> list[str] | None:
    if v is None:
        return None
    out: list[str] = []
    for d in v:
        d = d.strip().lower().lstrip("@")
        if not d:
            continue
        if not DOMAIN_RE.match(d):
            raise ValueError(f"{d!r} is not a domain name")
        if d not in out:
            out.append(d)
    if len(out) > 50:
        raise ValueError("at most 50 domains")
    return out


class ProviderFields(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    enabled: bool | None = None
    client_id: str | None = Field(default=None, max_length=500)
    # Write-only. Omit or null to keep the stored secret.
    client_secret: str | None = Field(default=None, max_length=2000)
    issuer: str | None = Field(default=None, max_length=500)
    tenant: str | None = Field(default=None, max_length=100)
    scopes: str | None = Field(default=None, max_length=500)
    allowed_domains: list[str] | None = None
    trust_email: bool | None = None
    match_by_email: bool | None = None

    @field_validator("allowed_domains")
    @classmethod
    def _allowed_domains(cls, v: list[str] | None) -> list[str] | None:
        return _domains(v)

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = " ".join(v.split())
        if v and not re.fullmatch(r"[\x21\x23-\x5b\x5d-\x7e ]+", v):
            raise ValueError("scopes contain invalid characters")
        return v

    @field_validator("tenant")
    @classmethod
    def _tenant(cls, v: str | None) -> str | None:
        if v and not TENANT_RE.match(v.strip()):
            raise ValueError("tenant must be a tenant ID, a domain, or common / organizations / consumers")
        return v.strip() if v is not None else None


class ProviderCreate(ProviderFields):
    kind: Kind
    slug: str | None = Field(default=None, max_length=40)


def _out(p: IdentityProvider, linked: int = 0) -> dict:
    return {
        "id": str(p.id),
        "slug": p.slug,
        "kind": p.kind.value,
        "display_name": p.display_name,
        "enabled": p.enabled,
        "usable": is_usable(p),
        "client_id": p.client_id,
        "client_secret_set": p.client_secret_enc is not None,
        "issuer": p.issuer,
        "tenant": p.tenant,
        "scopes": p.scopes,
        "default_scopes": oidc.DEFAULT_SCOPES[p.kind.value],
        "allowed_domains": list(p.allowed_domains or []),
        "trust_email": p.trust_email,
        "match_by_email": p.match_by_email,
        "redirect_uri": redirect_uri(p.slug),
        "linked_users": linked,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "updated_at": p.updated_at.isoformat() if p.updated_at else None,
    }


def _apply(p: IdentityProvider, body: ProviderFields, actor: uuid.UUID) -> list[str]:
    """Copy the given fields; returns the names of changed fields (secret included by name only)."""
    changed: list[str] = []
    for f in ("display_name", "client_id", "tenant", "scopes", "trust_email", "match_by_email", "enabled"):
        v = getattr(body, f)
        if v is not None:
            v = v.strip() if isinstance(v, str) else v
            if getattr(p, f) != v:
                setattr(p, f, v)
                changed.append(f)
    if body.issuer is not None:
        issuer = body.issuer.strip().rstrip("/")
        if issuer:
            try:
                oidc.normalize_issuer(issuer)
            except oidc.SSOError as e:
                raise HTTPException(400, "The issuer must be an https URL.") from e
        if p.issuer != issuer:
            p.issuer = issuer
            changed.append("issuer")
    if body.allowed_domains is not None and list(p.allowed_domains or []) != body.allowed_domains:
        p.allowed_domains = body.allowed_domains
        changed.append("allowed_domains")
    if body.client_secret:
        p.client_secret_enc = crypto.encrypt(body.client_secret.strip(), provider_secret_purpose(p.id))
        changed.append("client_secret")
    if p.kind == ProviderKind.oidc and not p.issuer:
        raise HTTPException(400, "Enter the issuer URL of your OpenID Connect provider.")
    if p.trust_email and not oidc.trust_email_allowed(p.kind.value, p.tenant):
        raise HTTPException(
            400,
            "“Treat email addresses as verified” is only available for your own OpenID Connect provider or a "
            "single-tenant Microsoft app (a tenant ID or domain, not common, organizations or consumers).",
        )
    if p.enabled and not (p.client_id and p.client_secret_enc):
        raise HTTPException(400, "Enter the client ID and client secret before enabling this provider.")
    p.updated_at = datetime.now(UTC)
    p.updated_by = actor
    return changed


async def _linked_counts(s) -> dict[uuid.UUID, int]:
    rows = (
        await s.execute(select(UserIdentity.provider_id, func.count()).group_by(UserIdentity.provider_id))
    ).all()
    return {pid: n for pid, n in rows}


@router.get("")
async def list_providers() -> list[dict]:
    async with db_session(is_admin=True) as s:
        rows = (await s.scalars(select(IdentityProvider).order_by(IdentityProvider.created_at))).all()
        counts = await _linked_counts(s)
    return [_out(p, counts.get(p.id, 0)) for p in rows]


@router.post("", status_code=201)
async def create_provider(body: ProviderCreate, request: Request, p: Principal = Depends(superadmin)) -> dict:
    slug = (body.slug or body.kind).strip().lower()
    if not SLUG_RE.match(slug):
        raise HTTPException(400, "The short name may use lower-case letters, digits and dashes (2–40).")
    async with db_session(is_admin=True) as s:
        if await s.scalar(select(IdentityProvider.id).where(IdentityProvider.slug == slug)):
            raise HTTPException(409, f"A provider named “{slug}” already exists.")
        prov = IdentityProvider(
            id=uuid.uuid4(),
            slug=slug,
            kind=ProviderKind(body.kind),
            display_name=(body.display_name or oidc.DISPLAY_NAMES[body.kind]).strip(),
            enabled=False,
            allowed_domains=[],
            trust_email=False,
            match_by_email=oidc.DEFAULT_MATCH_BY_EMAIL[body.kind],
        )
        changed = _apply(prov, body, p.user.id)
        s.add(prov)
        await s.flush()
        await s.refresh(prov)
        await audit(
            s,
            "admin.idp_create",
            actor=p.user.id,
            target_type="identity_provider",
            target_id=prov.id,
            ip=client_ip(request),
            slug=slug,
            kind=body.kind,
            fields=changed,
        )
        return _out(prov)


@router.patch("/{provider_id}")
async def update_provider(
    provider_id: uuid.UUID, body: ProviderFields, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    async with db_session(is_admin=True) as s:
        prov = await s.get(IdentityProvider, provider_id, with_for_update=True)
        if not prov:
            raise HTTPException(404, "Provider not found")
        changed = _apply(prov, body, p.user.id)
        await audit(
            s,
            "admin.idp_update",
            actor=p.user.id,
            target_type="identity_provider",
            target_id=prov.id,
            ip=client_ip(request),
            slug=prov.slug,
            fields=changed,
        )
        counts = await _linked_counts(s)
        await s.flush()
        await s.refresh(prov)
        return _out(prov, counts.get(prov.id, 0))


@router.delete("/{provider_id}", status_code=204)
async def delete_provider(
    provider_id: uuid.UUID, request: Request, p: Principal = Depends(superadmin)
) -> None:
    async with db_session(is_admin=True) as s:
        prov = await s.get(IdentityProvider, provider_id)
        if not prov:
            raise HTTPException(404, "Provider not found")
        linked = (await _linked_counts(s)).get(prov.id, 0)
        await s.delete(prov)
        await audit(
            s,
            "admin.idp_delete",
            actor=p.user.id,
            target_type="identity_provider",
            target_id=provider_id,
            ip=client_ip(request),
            slug=prov.slug,
            unlinked_identities=linked,
        )


@router.post("/{provider_id}/test")
async def test_provider(provider_id: uuid.UUID) -> dict:
    """Fetch the provider's discovery document to check the issuer / tenant (no sign-in happens)."""
    async with db_session(is_admin=True) as s:
        prov = await s.get(IdentityProvider, provider_id)
        if not prov:
            raise HTTPException(404, "Provider not found")
        cfg = to_config(prov)
    try:
        async with oidc.http_client() as http:
            ep = await oidc.endpoints(cfg, http)
    except oidc.SSOError as e:
        detail = {
            "provider_unreachable": "Could not reach the provider (it must be reachable at a public https address).",
            "provider_misconfigured": "The provider's settings don't match its discovery document.",
        }.get(e.code, "The provider's discovery document could not be read.")
        raise HTTPException(400, detail) from e
    return {
        "ok": True,
        "issuer": ep.issuer,
        "authorization_endpoint": ep.authorization_endpoint,
        "token_endpoint": ep.token_endpoint,
    }
