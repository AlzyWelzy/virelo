# SPDX-License-Identifier: AGPL-3.0-or-later
"""Optional alert webhook: URL checks (SSRF), signing, body formats, delivery results, SSRF-safe transport."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import pytest

from virelo.ops import webhook


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/hook",
        "http://[::1]/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://100.64.0.1/x",
        "http://93.184.215.14/hooks/abc",
        "ftp://example.org/x",
        "https://user:pw@example.org/x",
        "not a url",
        "https:///nohost",
    ],
)
async def test_check_url_refuses_internal_and_malformed(url):
    with pytest.raises(ValueError):
        await webhook.check_url(url)


async def test_check_url_accepts_public_ip_literal():
    assert await webhook.check_url(" https://93.184.215.14/hooks/abc ") == "https://93.184.215.14/hooks/abc"


@pytest.mark.parametrize("url", ["http://10.0.0.5/hook", "http://192.168.1.10:8080/x", "https://10.0.0.5/h"])
async def test_check_url_allows_the_local_network(url, monkeypatch):
    # The shared outbound rule (virelo.security.outbound): http:// is fine on the operator's own LAN.
    from virelo.security import outbound

    monkeypatch.setattr(outbound, "own_networks", lambda: ())
    assert await webhook.check_url(url) == url


def test_signature_matches_the_workspace_webhook_scheme():
    body = b'{"a":1}'
    header = webhook.sign("whsec_x", body, timestamp=1700000000)
    t, v1 = (p.split("=", 1)[1] for p in header.split(","))
    expected = hmac.new(b"whsec_x", b"1700000000." + body, hashlib.sha256).hexdigest()
    assert t == "1700000000" and v1 == expected


def test_url_hint_hides_the_path_token():
    assert webhook.url_hint("https://chat.example.org/hooks/SECRET-TOKEN") == "https://chat.example.org/…"


def test_body_formats():
    chat = webhook.build_body("chat", "opened", "[Virelo] CRITICAL x", "details", {"id": "1"})
    assert chat == {"text": "*[Virelo] CRITICAL x*\ndetails"}
    js = webhook.build_body("json", "escalated", "s", "t", {"id": "1", "severity": "critical"})
    assert js["type"] == "ops.alert" and js["alert"]["kind"] == "escalated" and js["incident"]["id"] == "1"


async def test_send_signs_and_reports_status():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["sig"] = req.headers[webhook.SIGNATURE_HEADER]
        seen["body"] = req.content
        return httpx.Response(204)

    r = await webhook.send("https://hooks.example.org/x", "whsec_k", {"x": 1}, httpx.MockTransport(handler))
    assert r.ok and r.status == 204
    t = seen["sig"].split(",")[0].split("=")[1]
    mac = hmac.new(b"whsec_k", f"{t}.".encode() + seen["body"], hashlib.sha256).hexdigest()
    assert seen["sig"].endswith(mac) and json.loads(seen["body"]) == {"x": 1}


async def test_send_does_not_follow_redirects_and_never_raises():
    redirect = httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "http://10.0.0.1/"}))
    r = await webhook.send("https://hooks.example.org/x", "k", {}, redirect)
    assert not r.ok and r.status == 302 and "redirects are not followed" in r.error

    def boom(_req):
        raise httpx.ConnectError("nope")

    r = await webhook.send("https://hooks.example.org/x", "k", {}, httpx.MockTransport(boom))
    assert not r.ok and r.status is None and "ConnectError" in r.error


async def test_default_transport_refuses_internal_addresses_at_connect_time():
    # No mock: the real SSRF-safe transport must refuse before any connection is made.
    r = await webhook.send("http://127.0.0.1:9/hook", "k", {})
    assert not r.ok and "private or internal" in r.error
