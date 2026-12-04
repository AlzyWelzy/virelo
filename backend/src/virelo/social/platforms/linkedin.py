# SPDX-License-Identifier: AGPL-3.0-or-later
"""LinkedIn member posts (Posts API, "Share on LinkedIn" + "Sign In with LinkedIn using OpenID Connect").

Needs a LinkedIn developer app configured by an administrator. Access tokens last 60 days; LinkedIn issues
refresh tokens only to approved partner apps, so most installations reconnect when a token expires (the account
is then marked "needs reconnecting"). Engagement numbers need partner-only permissions and are not fetched.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlencode

import httpx

from virelo.social.platforms.base import (
    AppConfig,
    Capabilities,
    Connected,
    MediaItem,
    Platform,
    PlatformError,
    Profile,
    PublishRequest,
    PublishResult,
    bearer,
    call,
    check,
    expires_in,
    json_of,
)

AUTH_URL = "https://www.linkedin.com/oauth/v2/authorization"
TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
API = "https://api.linkedin.com"
SCOPES = "openid profile w_member_social"
# LinkedIn's versioned REST API wants a YYYYMM version header; each version is supported for about a year. An
# administrator can set another one (admin console, "API version"), which reaches adapters as creds["_api_version"].
API_VERSION = "202610"


class LinkedIn(Platform):
    key = "linkedin"
    label = "LinkedIn"
    caps = Capabilities(
        char_limit=3000,
        max_images=9,
        max_videos=0,
        image_max_bytes=8 * 1024 * 1024,
        image_max_px=6000,
        image_mimes=("image/jpeg", "image/png", "image/gif"),
        metrics=False,
    )
    developer_console = "LinkedIn Developer Portal → My apps (products: Share on LinkedIn, Sign In with LinkedIn using OpenID Connect)"

    def authorize_url(
        self, app: AppConfig, *, redirect_uri: str, state: str, code_challenge: str, instance: str = ""
    ) -> str:
        q = {
            "response_type": "code",
            "client_id": app.client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "scope": SCOPES,
        }
        return f"{AUTH_URL}?{urlencode(q)}"

    async def exchange(self, http, app, *, code, redirect_uri, code_verifier, instance="") -> list[Connected]:
        tok = json_of(
            await call(
                http,
                "POST",
                TOKEN_URL,
                "Signing in to LinkedIn",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": app.client_id,
                    "client_secret": app.client_secret,
                },
            ),
            "Signing in to LinkedIn",
        )
        access = str(tok.get("access_token") or "")
        if not access:
            raise PlatformError("LinkedIn did not return an access token.", permanent=True)
        me = json_of(
            await call(http, "GET", f"{API}/v2/userinfo", "Reading the profile", headers=bearer(access)),
            "Reading the profile",
        )
        sub = str(me.get("sub") or "")
        if not sub:
            raise PlatformError("LinkedIn did not return the member id.", permanent=True)
        creds = {
            "access_token": access,
            "refresh_token": tok.get("refresh_token", ""),
            "author": f"urn:li:person:{sub}",
        }
        return [
            Connected(
                profile=Profile(
                    external_id=sub,
                    handle=str(me.get("name") or me.get("email") or sub),
                    display_name=str(me.get("name") or ""),
                    avatar_url=str(me.get("picture") or ""),
                    meta={"author": creds["author"]},
                ),
                creds=creds,
                expires_at=expires_in(tok.get("expires_in")),
            )
        ]

    async def refresh(self, http, creds, app):
        if not creds.get("refresh_token") or app is None:
            return None
        tok = json_of(
            await call(
                http,
                "POST",
                TOKEN_URL,
                "Refreshing the LinkedIn token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": creds["refresh_token"],
                    "client_id": app.client_id,
                    "client_secret": app.client_secret,
                },
            ),
            "Refreshing the LinkedIn token",
        )
        new = {
            **creds,
            "access_token": tok["access_token"],
            "refresh_token": tok.get("refresh_token", creds["refresh_token"]),
        }
        return new, expires_in(tok.get("expires_in"))

    def _headers(self, creds: dict[str, Any]) -> dict[str, str]:
        version = str(creds.get("_api_version") or API_VERSION)
        return {
            **bearer(creds["access_token"]),
            "LinkedIn-Version": version,
            "X-Restli-Protocol-Version": "2.0.0",
        }

    async def _image(self, http: httpx.AsyncClient, creds: dict[str, Any], m: MediaItem) -> str:
        init = (
            json_of(
                await call(
                    http,
                    "POST",
                    f"{API}/rest/images?action=initializeUpload",
                    f"Preparing the upload of {m.name}",
                    headers=self._headers(creds),
                    json={"initializeUploadRequest": {"owner": creds["author"]}},
                ),
                f"Preparing the upload of {m.name}",
            ).get("value")
            or {}
        )
        upload_url, urn = init.get("uploadUrl"), init.get("image")
        if not upload_url or not urn:
            raise PlatformError(f"LinkedIn did not accept {m.name} for upload.")
        if not str(upload_url).startswith("https://"):
            raise PlatformError("LinkedIn returned an unexpected upload address.", permanent=True)
        check(
            await call(
                http,
                "PUT",
                upload_url,
                f"Uploading {m.name}",
                headers={**bearer(creds["access_token"]), "Content-Type": m.mime},
                content=await m.read(),
                timeout=httpx.Timeout(300.0, connect=10.0),
            ),
            f"Uploading {m.name}",
        )
        return str(urn)

    async def publish(
        self, http: httpx.AsyncClient, creds: dict[str, Any], req: PublishRequest
    ) -> PublishResult:
        body: dict[str, Any] = {
            "author": creds["author"],
            "commentary": req.text,
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }
        urns = [await self._image(http, creds, m) for m in req.media]
        if len(urns) == 1:
            body["content"] = {"media": {"id": urns[0], "altText": req.media[0].alt[:4086]}}
        elif urns:
            body["content"] = {
                "multiImage": {
                    "images": [
                        {"id": u, "altText": m.alt[:4086]} for u, m in zip(urns, req.media, strict=True)
                    ]
                }
            }
        elif req.link:
            body["content"] = {
                "article": {
                    "source": req.link.url,
                    "title": req.link.title[:400] or req.link.url,
                    "description": req.link.description[:4086],
                }
            }
        r = await call(
            http, "POST", f"{API}/rest/posts", "Publishing", headers=self._headers(creds), json=body
        )
        check(r, "Publishing")
        urn = r.headers.get("x-restli-id") or r.headers.get("x-linkedin-id") or ""
        if not urn:
            raise PlatformError("LinkedIn accepted the post but did not return its id.", permanent=True)
        return PublishResult(
            external_id=urn, url=f"https://www.linkedin.com/feed/update/{quote(urn, safe=':')}/"
        )
