# SPDX-License-Identifier: AGPL-3.0-or-later
"""Smoke test against a real Virelo server. Skipped unless VIRELO_LIVE_BASE_URL and VIRELO_LIVE_API_KEY are set.

Creates (and removes) a small file, a chunked upload, a webhook pointing at example.com, and, unless
VIRELO_LIVE_CHAT=0 / VIRELO_LIVE_SEARCH=0, a conversation and a knowledge collection, in the key user's first
workspace (or VIRELO_LIVE_WORKSPACE).
"""

from __future__ import annotations

import os
import time

import pytest

import virelo

BASE = os.environ.get("VIRELO_LIVE_BASE_URL")
KEY = os.environ.get("VIRELO_LIVE_API_KEY")
pytestmark = pytest.mark.skipif(not (BASE and KEY), reason="set VIRELO_LIVE_BASE_URL and VIRELO_LIVE_API_KEY")
CHAT = os.environ.get("VIRELO_LIVE_CHAT", "1") != "0"
SEARCH = os.environ.get("VIRELO_LIVE_SEARCH", "1") != "0"
DOC = b"# Live test\n\nThe Virelo SDK live test lighthouse flashes green every 9 seconds.\n"


@pytest.fixture(scope="module")
def v():
    with virelo.Client(BASE, KEY, workspace_id=os.environ.get("VIRELO_LIVE_WORKSPACE")) as c:
        yield c


def test_account(v):
    me = v.me()
    assert me.user.email and me.workspaces
    assert v.workspace_id() in {w.id for w in v.workspaces.list()}


def test_uploads_and_events(v):
    a = v.assets.upload(DOC, name="sdk-live.md")
    try:
        assert v.assets.download(a.id) == DOC
        b = v.assets.upload(DOC * 3, name="sdk-live-chunked.md", chunked=True)
        try:
            assert b.size_bytes == len(DOC) * 3 and v.assets.download(b.id) == DOC * 3
        finally:
            v.assets.delete(b.id)
        deadline = time.time() + 30
        while time.time() < deadline:
            if any(e.data.get("asset_id") == a.id for e in v.events.list(type="asset.created", limit=50)):
                break
            time.sleep(1)
        else:
            pytest.fail("no asset.created event")
    finally:
        v.assets.delete(a.id)
    with pytest.raises(virelo.NotFoundError):
        v.assets.get(a.id)


def test_webhook_lifecycle(v):
    hook = v.webhooks.create("https://example.com/virelo-sdk-live", ["job.*"], name="sdk live test")
    try:
        assert hook.secret and hook.secret.startswith("whsec_")
        assert v.webhooks.get(hook.id).secret is None
        d = v.webhooks.ping(hook.id)
        deadline = time.time() + 60
        while time.time() < deadline and d.status in ("pending", "retrying"):
            time.sleep(1)
            d = v.webhooks.delivery(d.id)
        assert d.attempts == 1 and (d.response_status is not None or d.error)
        assert d.status in ("succeeded", "failed")
        assert any(x.id == d.id for x in v.webhooks.deliveries(hook.id))
    finally:
        v.webhooks.delete(hook.id)
    assert {t.type for t in v.webhooks.event_types()} >= {"job.succeeded", "asset.created"}


@pytest.mark.skipif(not SEARCH, reason="VIRELO_LIVE_SEARCH=0")
def test_knowledge_and_jobs(v):
    col = v.knowledge.create_collection("SDK live test")
    try:
        a = v.assets.upload(DOC, name="sdk-live-kb.md")
        doc = v.knowledge.add_document(col.id, asset_id=a.id)
        job = v.jobs.wait(doc.job_id, timeout=600)
        assert job.status == "succeeded", job.error
        hits = v.knowledge.search("How often does the lighthouse flash?", collection_ids=[col.id])
        assert hits and "9 seconds" in hits[0].text
        v.assets.delete(a.id)
    finally:
        v.knowledge.delete_collection(col.id)


@pytest.mark.skipif(not CHAT, reason="VIRELO_LIVE_CHAT=0")
def test_chat(v):
    stream = v.chat.stream("Reply with exactly the word PONG and nothing else.")
    types = [e.type for e in stream]
    try:
        assert types[-1] == "done" and stream.run.status == "succeeded", stream.run.error
        assert "pong" in stream.text.lower()
        res = v.chat.ask("Now reply with exactly the word PING.", conversation_id=stream.conversation_id)
        assert res.ok and "ping" in res.answer.lower()
    finally:
        v.conversations.delete(stream.conversation_id)
