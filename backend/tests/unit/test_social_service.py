# SPDX-License-Identifier: AGPL-3.0-or-later
"""Social domain rules without a database: account policy, approval rules, per-target checks, response shapes
(never any credentials), credential encryption, scheduling bounds, the AI assist output and the job kinds."""

from __future__ import annotations

import base64
import os
import uuid
from datetime import timedelta

import pytest
from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from virelo.config import get_settings
from virelo.db.models import WorkspaceRole
from virelo.db.models_social import SocialAccount, SocialPost, SocialPostTarget, SocialSettings
from virelo.jobs import base as jobs_base
from virelo.jobs.handlers import social as social_jobs
from virelo.security import crypto
from virelo.social import service
from virelo.social.activities import decrypt_creds, encrypt_creds
from virelo.social.platforms.base import MediaItem


@pytest.fixture
def keys(tmp_path, monkeypatch):
    (tmp_path / "master.key").write_text(base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("VIRELO_SECRETS_DIR", str(tmp_path))
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()
    yield tmp_path
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()


def _account(platform: str = "mastodon", **kw) -> SocialAccount:
    base = dict(id=uuid.uuid4(), workspace_id=uuid.uuid4(), platform=platform, instance_url="", external_id="1",
                handle="@a", display_name="A", avatar_url="", profile_url="", status="active", last_error="",
                policy={}, meta={})  # fmt: skip
    return SocialAccount(**{**base, **kw})


def _post(**kw) -> SocialPost:
    base = dict(id=uuid.uuid4(), workspace_id=uuid.uuid4(), body="Hello", hashtags=[], link_url="", media=[],
                status="draft", dry_run=False, via_api=False)  # fmt: skip
    return SocialPost(**{**base, **kw})


def _settings(**kw) -> SocialSettings:
    return SocialSettings(**{"workspace_id": uuid.uuid4(), "require_approval": False, "paused": False,
                             "default_dry_run": False, "brand_voice": "", **kw})  # fmt: skip


# ---------------------------------------------------------------------------- policy


def test_default_policy_per_platform():
    assert service.default_policy("mastodon") == {"max_per_day": 25, "min_gap_minutes": 0, "autonomous": False,
                                                  "visibility": "public"}  # fmt: skip
    assert service.default_policy("x")["max_per_day"] == 15
    assert service.default_policy("tiktok")["privacy"] == "PUBLIC_TO_EVERYONE"


def test_clean_policy_validates_and_merges():
    cur = {"max_per_day": 10, "autonomous": True}
    out = service.clean_policy("mastodon", {"min_gap_minutes": 30, "visibility": "unlisted"}, cur)
    assert out == {"max_per_day": 10, "min_gap_minutes": 30, "autonomous": True, "visibility": "unlisted"}
    for bad in ({"max_per_day": 0}, {"max_per_day": 501}, {"min_gap_minutes": -1}, {"visibility": "direct"}):
        with pytest.raises(HTTPException) as e:
            service.clean_policy("mastodon", bad)
        assert e.value.status_code == 422
    # Choices of other platforms are ignored, not stored.
    assert "privacy" not in service.clean_policy("mastodon", {"privacy": "SELF_ONLY"})


# ---------------------------------------------------------------------------- approvals


def test_needs_approval():
    acc, auto = _account(), _account(policy={"autonomous": True})
    on, off = _settings(require_approval=True), _settings()
    assert service.needs_approval(on, WorkspaceRole.member, _post(), [acc])
    assert not service.needs_approval(on, WorkspaceRole.admin, _post(), [acc])
    assert not service.needs_approval(on, WorkspaceRole.owner, _post(), [acc])
    assert not service.needs_approval(off, WorkspaceRole.member, _post(), [acc])
    # Posts made through an API key need a person's approval unless every account allows autonomy.
    assert service.needs_approval(off, WorkspaceRole.owner, _post(via_api=True), [acc])
    assert service.needs_approval(off, WorkspaceRole.owner, _post(via_api=True), [auto, acc])
    assert not service.needs_approval(off, WorkspaceRole.owner, _post(via_api=True), [auto])


# ---------------------------------------------------------------------------- checks and shapes


def test_check_target_renders_and_reports_problems():
    post = _post(body="Hi", hashtags=["news"], link_url="https://a.example")
    acc = _account(meta={"char_limit": 20})
    t = SocialPostTarget(id=uuid.uuid4(), post_id=post.id, account_id=acc.id, text="")
    out = service.check_target(post, t, acc, [])
    assert out["text"] == "Hi\n\nhttps://a.example\n\n#news"
    assert out["limit"] == 20 and out["characters"] == 2 + 2 + 23 + 2 + 5
    assert out["problems"] == [f"Text is {out['characters']} characters; Mastodon allows 20."]
    # A per-account text replaces the body; a reconnect is reported first.
    t.text = "Short"
    out = service.check_target(post, t, _account(status="needs_reauth"), [])
    assert out["text"].startswith("Short") and out["problems"][0] == "This account needs to be reconnected."
    video = MediaItem(asset_id="v", name="v.mov", mime="video/x-msvideo", kind="video", size=10)
    yt = service.check_target(_post(body="Title"), t, _account("bluesky"), [video])
    assert "Videos can't be published to Bluesky through its API yet." in yt["problems"]


def test_account_and_post_output_never_contain_credentials():
    acc = _account(meta={"char_limit": 1000})
    out = service.account_out(acc)
    assert out["char_limit"] == 1000 and out["policy"]["visibility"] == "public"
    assert not {"secret_enc", "creds", "access_token", "meta"} & set(out)
    post = _post(status="scheduled")
    p = service.post_out(post, [])
    assert p["status"] == "scheduled" and p["targets"] == [] and p["link_url"] is None
    assert service.workflow_id(post.id) == f"social-post-{post.id}"
    assert service.post_link(post) == f"/w/{post.workspace_id}/social?tab=queue&post={post.id}"


def test_credentials_are_bound_to_their_account(keys):
    a, b = uuid.uuid4(), uuid.uuid4()
    blob = encrypt_creds(a, {"access_token": "secret-token"})
    assert b"secret-token" not in blob
    assert decrypt_creds(a, blob) == {"access_token": "secret-token"}
    with pytest.raises(InvalidTag):
        decrypt_creds(b, blob)  # a blob copied to another account row does not decrypt


def test_schedule_time_bounds():
    from virelo.api.routers.social import _check_link, _when

    now = service.now()
    assert abs((_when(None) - now).total_seconds()) < 5
    assert _when(now + timedelta(days=2)) == now + timedelta(days=2)
    for bad in (now - timedelta(hours=1), now + timedelta(days=400)):
        with pytest.raises(HTTPException):
            _when(bad)
    assert _check_link(" https://a.example ") == "https://a.example"
    with pytest.raises(ValueError):
        _check_link("javascript:alert(1)")


def test_admin_api_version_format():
    from virelo.api.routers.admin_social import VERSION_RE

    assert VERSION_RE.match("v23.0") and VERSION_RE.match("202610")
    assert not VERSION_RE.match("latest") and not VERSION_RE.match("v23")


# ---------------------------------------------------------------------------- AI assist and job kinds


async def test_assist_with_test_model_keeps_only_requested_platforms():
    inp = social_jobs.AssistIn(brief="Launch of our new release", platforms=["x", "bluesky"],
                               brand_voice="Friendly, plain words.", link_url="https://a.example")  # fmt: skip
    instructions = social_jobs._instructions(inp)
    assert "Friendly, plain words." in instructions and "- x (X): at most 280" in instructions
    assert "https://a.example" in social_jobs._prompt(inp)
    model = TestModel(custom_output_args={
        "text": "We shipped it.",
        "variants": [{"platform": "X", "text": "x" * 300}, {"platform": "bluesky", "text": "Shipped!"},
                     {"platform": "linkedin", "text": "not requested"}, {"platform": "bluesky", "text": "dup"}],
        "hashtags": ["#Release", "release", "news"],
    })  # fmt: skip
    agent = Agent(model, output_type=social_jobs.AssistOut, instructions=instructions)
    result = await agent.run(social_jobs._prompt(inp))
    out = social_jobs.clean_assist(result.output, inp)
    assert out["text"] == "We shipped it."
    assert set(out["variants"]) == {"x", "bluesky"}
    assert out["variants"]["x"]["over_limit"] and out["variants"]["x"]["limit"] == 280
    assert out["variants"]["bluesky"] == {
        "text": "Shipped!",
        "characters": 8,
        "limit": 300,
        "over_limit": False,
    }
    assert out["hashtags"] == ["Release", "news"]


def test_job_kinds_are_registered_on_the_right_queues():
    kinds = jobs_base.KINDS
    assert kinds["social.assist"].queue == "cpu-default"
    assert kinds["social.media.prepare"].queue == "cpu-media"
    assert kinds["social.metrics"].queue == "cpu-default"
    assert not any(kinds[k].direct for k in ("social.assist", "social.media.prepare", "social.metrics"))
