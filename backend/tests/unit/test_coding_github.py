# SPDX-License-Identifier: AGPL-3.0-or-later
"""GitHub helper: token handling, URL parsing and REST error mapping (no network)."""

from __future__ import annotations

import base64
import os
import uuid

import httpx
import pytest
from cryptography.exceptions import InvalidTag

from virelo.config import get_settings
from virelo.security import crypto
from virelo.services import github


@pytest.fixture
def keys(tmp_path, monkeypatch):
    (tmp_path / "master.key").write_text(base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("VIRELO_SECRETS_DIR", str(tmp_path))
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()
    yield tmp_path
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()


class FakeSession:
    def __init__(self) -> None:
        self.added: list = []
        self.cred = None

    async def scalar(self, _stmt):
        return self.cred

    def add(self, obj) -> None:
        self.added.append(obj)
        self.cred = obj

    async def flush(self) -> None:
        pass


async def test_token_is_stored_encrypted_and_bound_to_the_user(keys):
    s = FakeSession()
    uid, other = uuid.uuid4(), uuid.uuid4()
    token = "github_pat_" + "A" * 70
    cred = await github.store_token(s, uid, token, "octocat")
    assert token.encode() not in cred.token_enc
    assert cred.token_hint == "gith…AAAA" and token not in cred.token_hint
    got = await github.get_token(s, uid)
    assert got == (token, "octocat") and cred.last_used_at is not None
    # The ciphertext is bound to its user: copying it to another user's row does not decrypt.
    with pytest.raises(InvalidTag):
        crypto.decrypt(cred.token_enc, f"git-credential:{other}:github")


def test_repo_urls():
    assert github.repo_from_url("https://github.com/octo/hello.git") == "octo/hello"
    assert github.repo_from_url("https://github.com/octo/hello") == "octo/hello"
    assert github.repo_from_url("https://gitlab.com/octo/hello") is None
    assert github.repo_from_url("https://github.com/octo/hello/../../x") is None
    assert github.REPO_RE.match("octo/hello-world.js")
    assert not github.REPO_RE.match("octo/../x/y")
    assert github.TOKEN_RE.match("ghp_" + "a" * 36)
    assert not github.TOKEN_RE.match("ghp_abc def" + "a" * 30)


async def test_requests_send_token_and_map_errors(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": "octocat"})
        if request.url.path == "/repos/o/r/pulls":
            return httpx.Response(
                422, json={"message": "Validation Failed", "errors": [{"message": "No commits"}]}
            )
        return httpx.Response(401, json={"message": "Bad credentials"})

    t = httpx.MockTransport(handler)
    assert await github.whoami("tok", transport=t) == "octocat"
    assert seen[0].headers["authorization"] == "Bearer tok"
    assert seen[0].url.host == "api.github.com"
    with pytest.raises(github.GitHubError) as e:
        await github.request("tok", "POST", "/repos/o/r/pulls", json_body={}, transport=t)
    assert e.value.status == 400 and "No commits" in e.value.message
    with pytest.raises(github.GitHubError) as e:
        await github.request("tok", "GET", "/other", transport=t)
    assert "rejected the token" in e.value.message
    # The token never appears in an error message.
    assert "tok" not in e.value.message.replace("token", "")


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("VIRELO_GITHUB_ENABLED", raising=False)
    get_settings.cache_clear()
    assert github.enabled() is False
    get_settings.cache_clear()


def test_pr_out():
    pr = {
        "number": 3,
        "title": "t",
        "state": "open",
        "html_url": "u",
        "head": {"ref": "f"},
        "base": {"ref": "main"},
    }
    out = github.pr_out(pr)
    assert out["number"] == 3 and out["head"] == "f" and out["base"] == "main" and out["url"] == "u"
