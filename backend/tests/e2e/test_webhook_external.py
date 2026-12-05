# SPDX-License-Identifier: AGPL-3.0-or-later
"""A real outgoing webhook to a public request inspector (webhook.site), checked from the receiver's side.

Opt-in, because it sends a test event to a third-party site:

    VIRELO_E2E_EXTERNAL=1 infrastructure/tests/e2e.sh tests/e2e/test_webhook_external.py

It creates a throwaway webhook.site URL, registers it as a workspace webhook, sends the test event and a real
asset.created event, then reads what webhook.site received and verifies the Virelo-Signature with the secret.
The payload contains only test data (an @example.com workspace, a made-up file name). With the egress proxy
in the stack the connection goes through it (check `docker compose logs egress`).
"""

from __future__ import annotations

import json
import os
import time

import httpx
import pytest

from tests.e2e.test_m1_flow import owner_db, reset_rate_limits, signup_and_activate  # noqa: F401
from tests.e2e.test_m2_flow import admin_client
from virelo.services.webhooks import SIGNATURE_HEADER, verify

INSPECTOR = "https://webhook.site"

pytestmark = pytest.mark.skipif(
    os.environ.get("VIRELO_E2E_EXTERNAL") != "1", reason="sends to webhook.site; set VIRELO_E2E_EXTERNAL=1"
)


def received(token: str, want: int, timeout: float = 120) -> list[dict]:
    deadline = time.time() + timeout
    got: list[dict] = []
    while time.time() < deadline:
        r = httpx.get(f"{INSPECTOR}/token/{token}/requests", params={"sorting": "oldest"}, timeout=30)
        r.raise_for_status()
        got = r.json()["data"]
        if len(got) >= want:
            return got
        time.sleep(3)
    raise AssertionError(f"webhook.site received {len(got)} of {want} requests")


def header(req: dict, name: str) -> str:
    v = {k.lower(): v for k, v in req["headers"].items()}[name.lower()]
    return v[0] if isinstance(v, list) else v


def test_delivery_to_a_public_receiver(owner_db):  # noqa: F811
    token = httpx.post(f"{INSPECTOR}/token", timeout=30).raise_for_status().json()["uuid"]
    try:
        admin = admin_client(owner_db)
        _, alice = signup_and_activate(owner_db, admin, "alice")
        ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
        r = alice.post(
            f"/api/workspaces/{ws}/webhooks",
            json={"url": f"{INSPECTOR}/{token}", "events": ["asset.*"], "name": "e2e external"},
        )
        assert r.status_code == 201, r.text
        hook = r.json()
        secret = hook["secret"]

        assert alice.post(f"/api/webhooks/{hook['id']}/ping").status_code == 202
        r = alice.post(f"/api/workspaces/{ws}/assets", files={"file": ("e2e-external.md", b"# test\n")})
        assert r.status_code == 201, r.text
        asset_id = r.json()["id"]

        reqs = received(token, 2)
        types = {}
        for req in reqs:
            body = req["content"].encode()
            assert req["method"] == "POST"
            assert header(req, "content-type").startswith("application/json")
            assert header(req, "user-agent").startswith("Virelo-Webhooks/")
            sig = header(req, SIGNATURE_HEADER)
            # The signature was made over the exact bytes that arrived; webhook.site keeps them verbatim.
            assert verify(secret, body, sig, tolerance_s=600), sig
            assert not verify("whsec_wrong", body, sig, tolerance_s=600)
            payload = json.loads(body)
            types[payload["type"]] = payload
        assert types["webhook.ping"]["data"]["webhook_id"] == hook["id"]
        assert types["asset.created"]["data"]["asset_id"] == asset_id
        assert types["asset.created"]["workspace_id"] == ws

        # ...and Virelo recorded both as succeeded with webhook.site's 200.
        ds = alice.get(f"/api/webhooks/{hook['id']}/deliveries").json()
        assert {
            d["event_type"] for d in ds if d["status"] == "succeeded" and d["response_status"] == 200
        } >= {
            "webhook.ping",
            "asset.created",
        }, ds
    finally:
        httpx.delete(f"{INSPECTOR}/token/{token}", timeout=30)
