# SPDX-License-Identifier: AGPL-3.0-or-later
"""Webhooks and the event bus: signatures, filters, URL checks, single delivery attempts, secrets at rest."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy.orm import Session

from virelo.services import events
from virelo.services import webhooks as wh

SECRET = "whsec_" + "a" * 43


# ---------------------------------------------------------------------------- signatures


def test_sign_and_verify_roundtrip():
    body = b'{"id":"e1","type":"job.succeeded"}'
    header = wh.sign(SECRET, body)
    assert header.startswith("t=") and ",v1=" in header
    assert wh.verify(SECRET, body, header)


def test_signature_is_hmac_sha256_over_timestamp_dot_body():
    body = b'{"a":1}'
    header = wh.sign(SECRET, body, timestamp=1_700_000_000)
    expected = hmac.new(SECRET.encode(), b"1700000000." + body, hashlib.sha256).hexdigest()
    assert header == f"t=1700000000,v1={expected}"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b, h: (b + b" ", h),  # body changed
        lambda b, h: (b, h.replace("v1=", "v1=0")),  # signature changed
        lambda b, h: (b, "garbage"),
        lambda b, h: (b, ""),
    ],
)
def test_verify_rejects_tampering(mutate):
    body = b'{"x":true}'
    b2, h2 = mutate(body, wh.sign(SECRET, body))
    assert not wh.verify(SECRET, b2, h2)


def test_verify_rejects_wrong_secret_and_stale_timestamp():
    body = b"{}"
    assert not wh.verify("whsec_other", body, wh.sign(SECRET, body))
    old = wh.sign(SECRET, body, timestamp=int(time.time()) - 3600)
    assert not wh.verify(SECRET, body, old)
    assert wh.verify(SECRET, body, old, tolerance_s=7200)


def test_verify_accepts_any_of_several_v1_values():
    body = b"{}"
    t = int(time.time())
    good = wh.sign(SECRET, body, t).split("v1=")[1]
    assert wh.verify(SECRET, body, f"t={t},v1={'0' * 64},v1={good}")


def test_body_encoding_is_deterministic():
    a = wh.encode_body({"b": 1, "a": {"y": 2, "x": 1}})
    b = wh.encode_body({"a": {"x": 1, "y": 2}, "b": 1})
    assert a == b == b'{"a":{"x":1,"y":2},"b":1}'


def test_new_secret_and_hint():
    s = wh.new_secret()
    assert s.startswith("whsec_") and len(s) > 40
    assert wh.new_secret() != s
    hint = wh.secret_hint(s)
    assert hint.startswith(s[:10]) and hint.endswith("…") and len(hint) <= 16
    # A custom secret (no prefix) reveals only 4 characters.
    assert wh.secret_hint("my-own-long-secret-value-123") == "my-o…"


def test_secret_encrypted_with_per_webhook_purpose(tmp_path, monkeypatch):
    from virelo.config import get_settings
    from virelo.security import crypto

    (tmp_path / "master.key").write_text(base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("VIRELO_SECRETS_DIR", str(tmp_path))
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()
    try:
        a, b = uuid.uuid4(), uuid.uuid4()
        blob = wh.encrypt_secret(a, SECRET)
        assert SECRET.encode() not in blob
        assert wh.decrypt_secret(a, blob) == SECRET
        with pytest.raises(InvalidTag):  # bound to the webhook id: another hook's key cannot open it
            wh.decrypt_secret(b, blob)
    finally:
        get_settings.cache_clear()
        crypto._master_keys.cache_clear()


# ---------------------------------------------------------------------------- filters and envelopes


def test_validate_filters():
    assert events.validate_filters(["job.*", " run.succeeded ", "job.*"]) == ["job.*", "run.succeeded"]
    assert events.validate_filters(["*"]) == ["*"]
    for bad in (["nope"], ["jobs.*"], [], ["  "]):
        with pytest.raises(ValueError):
            events.validate_filters(bad)


@pytest.mark.parametrize(
    ("filters", "event_type", "want"),
    [
        (["*"], "job.succeeded", True),
        (["job.*"], "job.failed", True),
        (["job.*"], "jobs.weird", False),
        (["knowledge.*"], "knowledge.document.ready", True),
        (["knowledge.document.*"], "knowledge.document.failed", True),
        (["run.succeeded"], "run.failed", False),
        ([], "run.failed", False),
        (["*"], "webhook.ping", False),  # pings are only ever sent explicitly
    ],
)
def test_matches(filters, event_type, want):
    assert events.matches(filters, event_type) is want


def test_envelope_shape():
    eid, ws = uuid.uuid4(), uuid.uuid4()
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    env = events.envelope(eid, ws, "asset.created", {"asset_id": "x"}, at)
    assert env == {
        "id": str(eid),
        "type": "asset.created",
        "created_at": "2026-01-02T03:04:05+00:00",
        "workspace_id": str(ws),
        "data": {"asset_id": "x"},
    }


def test_oversized_event_data_is_trimmed_but_keeps_ids():
    data = {"job_id": "j1", "status": "succeeded", "output": {"blob": "x" * (events.MAX_DATA_BYTES + 10)}}
    out = events._bounded(data)
    assert out["job_id"] == "j1" and out["status"] == "succeeded" and out["truncated"] is True
    assert "output" not in out
    small = {"a": uuid.uuid4(), "b": datetime(2026, 1, 1, tzinfo=UTC)}
    assert events._bounded(small) == {"a": str(small["a"]), "b": "2026-01-01 00:00:00+00:00"}


def test_every_emitted_type_is_in_the_catalogue():
    for t in (
        "run.succeeded",
        "run.failed",
        "run.cancelled",
        "job.succeeded",
        "job.failed",
        "job.cancelled",
        "asset.created",
        "knowledge.document.ready",
        "knowledge.document.failed",
    ):
        assert t in events.EVENT_TYPES


async def test_emit_on_commit_fires_only_after_commit(monkeypatch):
    calls: list[tuple] = []

    async def fake_emit(ws, type_, data):
        calls.append((ws, type_, data))

    monkeypatch.setattr(events, "emit_event", fake_emit)
    s = Session()
    s.begin()
    events.emit_on_commit(s, "ws-1", "asset.created", {"asset_id": "a"})
    assert calls == []
    s.commit()
    await events.drain_pending()
    assert calls == [("ws-1", "asset.created", {"asset_id": "a"})]

    s2 = Session()
    s2.begin()
    events.emit_on_commit(s2, "ws-2", "asset.created", {})
    s2.rollback()
    await events.drain_pending()
    assert len(calls) == 1  # rolled back: nothing emitted


# ---------------------------------------------------------------------------- URL checks


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/hook",
        # (10.0.0.5 and 192.168.1.10 are the local network: allowed since harden_content r2)
        "http://169.254.169.254/latest/meta-data",
        "http://100.64.0.1/",
        "http://[::1]:8080/",
        "http://[::ffff:127.0.0.1]/",
        "http://0.0.0.0/",
    ],
)
async def test_check_url_refuses_private_addresses(url):
    with pytest.raises(ValueError, match="private or internal"):
        await wh.check_url(url)


@pytest.mark.parametrize(
    "url", ["ftp://example.com/x", "file:///etc/passwd", "https://user:pw@93.184.215.14/", "not a url"]
)
async def test_check_url_refuses_bad_schemes_and_credentials(url):
    with pytest.raises(ValueError):
        await wh.check_url(url)


async def test_check_url_accepts_public_literal():
    assert await wh.check_url(" https://93.184.215.14/hooks/virelo ") == "https://93.184.215.14/hooks/virelo"


# ---------------------------------------------------------------------------- delivery attempts


PAYLOAD = {"id": "evt-1", "type": "job.succeeded", "created_at": "x", "workspace_id": "w", "data": {"a": 1}}


def _mock(status: int, body: bytes = b"ok", headers: dict | None = None, seen: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, content=body, headers=headers or {})

    return httpx.MockTransport(handler)


async def test_attempt_success_sends_signed_request():
    seen: list[httpx.Request] = []
    res = await wh.attempt(
        "https://hooks.example.com/in",
        SECRET,
        PAYLOAD,
        delivery_id="d-1",
        attempt_no=2,
        transport=_mock(204, b"", seen=seen),
    )
    assert res.ok and res.status == 204 and not res.error
    req = seen[0]
    assert req.method == "POST" and req.headers["content-type"] == "application/json"
    assert req.headers["virelo-event-id"] == "evt-1"
    assert req.headers["virelo-event-type"] == "job.succeeded"
    assert req.headers["virelo-delivery-id"] == "d-1"
    assert req.headers["virelo-delivery-attempt"] == "2"
    assert req.headers["user-agent"].startswith("Virelo-Webhooks/")
    assert req.content == wh.encode_body(PAYLOAD)
    assert wh.verify(SECRET, req.content, req.headers["virelo-signature"])
    assert json.loads(req.content) == PAYLOAD


async def test_attempt_failure_records_status_and_truncated_body():
    res = await wh.attempt(
        "https://h.example/x",
        SECRET,
        PAYLOAD,
        delivery_id="d",
        attempt_no=1,
        transport=_mock(500, b"e" * 10_000),
    )
    assert not res.ok and res.status == 500 and res.error == "HTTP 500" and not res.permanent
    assert len(res.body) == wh.MAX_RESPONSE_BYTES


async def test_attempt_gone_is_permanent():
    res = await wh.attempt(
        "https://h.example/x", SECRET, PAYLOAD, delivery_id="d", attempt_no=1, transport=_mock(410)
    )
    assert not res.ok and res.permanent


async def test_attempt_does_not_follow_redirects():
    seen: list[httpx.Request] = []
    t = _mock(302, b"", {"location": "http://127.0.0.1/admin"}, seen)
    res = await wh.attempt("https://h.example/x", SECRET, PAYLOAD, delivery_id="d", attempt_no=1, transport=t)
    assert not res.ok and res.status == 302 and "redirects are not followed" in res.error
    assert len(seen) == 1


async def test_attempt_network_error_never_raises():
    def boom(request):
        raise httpx.ConnectError("connection refused")

    res = await wh.attempt(
        "https://h.example/x",
        SECRET,
        PAYLOAD,
        delivery_id="d",
        attempt_no=1,
        transport=httpx.MockTransport(boom),
    )
    assert not res.ok and res.status is None and "ConnectError" in res.error


async def test_attempt_through_guarded_transport_refuses_private_target():
    # The real (SSRF-safe) transport: a literal private address is refused at connect time.
    res = await wh.attempt("http://127.0.0.1:9/hook", SECRET, PAYLOAD, delivery_id="d", attempt_no=1)
    assert not res.ok and "private or internal" in res.error
    assert res.permanent and res.refused  # the webhook is switched off with this reason


def test_retry_schedule_spans_about_a_day():
    total = sum(wh.RETRY_SCHEDULE)
    assert wh.RETRY_SCHEDULE[0] == 0
    assert list(wh.RETRY_SCHEDULE) == sorted(wh.RETRY_SCHEDULE)
    assert 18 * 3600 <= total <= 26 * 3600


# ---------------------------------------------------------------------------- review hardening


def test_verify_never_raises_on_hostile_headers():
    body = b"{}"
    for header in ("t=1,v1=é", "t=١٢٣,v1=ab", "t=,v1=", "v1=abc", "t=abc,v1=abc", "", "t=1"):
        assert wh.verify(SECRET, body, header) is False
    # Whitespace around parts is tolerated.
    good = wh.sign(SECRET, body).replace(",", ", ")
    assert wh.verify(SECRET, body, good)


async def test_dns_rebinding_is_refused_at_delivery_time(monkeypatch):
    """The name resolves to a public address when the webhook is saved and to a private one at delivery:
    the guarded transport resolves again at connect time and refuses."""
    import asyncio
    import socket

    answers = iter(["93.184.215.14", "127.0.0.1", "127.0.0.1"])
    asked: list[str] = []

    async def fake_getaddrinfo(self, host, port, *a, **kw):
        asked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), port or 0))]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", fake_getaddrinfo)
    assert await wh.check_url("https://rebind.example/hook") == "https://rebind.example/hook"
    res = await wh.attempt("https://rebind.example/hook", SECRET, PAYLOAD, delivery_id="d", attempt_no=1)
    assert not res.ok and res.status is None
    assert "private or internal" in res.error
    assert asked[:2] == ["rebind.example", "rebind.example"]


async def test_attempt_has_an_overall_deadline(monkeypatch):
    """A receiver that trickles its response cannot hold the attempt open past the deadline."""
    import asyncio

    monkeypatch.setattr(wh, "ATTEMPT_DEADLINE_S", 0.3)

    async def trickle():
        while True:
            await asyncio.sleep(0.05)
            yield b"."

    async def handler(request):
        return httpx.Response(200, content=trickle())

    monkeypatch.setattr(wh, "MAX_RESPONSE_BYTES", 10**9)
    res = await wh.attempt(
        "https://h.example/x",
        SECRET,
        PAYLOAD,
        delivery_id="d",
        attempt_no=1,
        transport=httpx.MockTransport(handler),
    )
    assert not res.ok and "Timed out" in res.error


async def test_unexpected_client_errors_never_raise():
    def boom(request):
        raise RuntimeError("unexpected")

    res = await wh.attempt(
        "https://h.example/x",
        SECRET,
        PAYLOAD,
        delivery_id="d",
        attempt_no=1,
        transport=httpx.MockTransport(boom),
    )
    assert not res.ok and "RuntimeError" in res.error


async def test_delivery_that_cannot_be_queued_is_marked_failed(monkeypatch):
    import virelo.temporal_client as tc

    async def down():
        raise ConnectionError("temporal is down")

    marked: list[uuid.UUID] = []

    async def mark(did):
        marked.append(did)

    monkeypatch.setattr(tc, "get_client", down)
    monkeypatch.setattr(wh, "_mark_unqueued", mark)
    did = uuid.uuid4()
    assert await wh.start_delivery(did) is False
    assert marked == [did]


def test_hook_output_never_contains_the_secret():
    from types import SimpleNamespace

    from virelo.api.routers.webhooks import hook_out

    h = SimpleNamespace(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        name="n",
        url="https://h.example/x",
        events=["*"],
        active=True,
        disabled_reason="",
        failure_count=0,
        secret_hint="whsec_abcd…",
        secret_enc=b"ciphertext",
        last_success_at=None,
        last_failure_at=None,
        created_at=None,
        updated_at=None,
    )
    out = hook_out(h)  # type: ignore[arg-type]
    assert "secret" not in out and "secret_enc" not in out
    assert "ciphertext" not in json.dumps(out)
