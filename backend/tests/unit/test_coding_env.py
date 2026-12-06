# SPDX-License-Identifier: AGPL-3.0-or-later
"""Project environment variables: names the sandbox reserves are refused, values are sealed per project and
name, and secret values are masked in command output."""

from __future__ import annotations

import base64
import os
import uuid

import pytest

from virelo.api.routers.coding_sessions import _slug
from virelo.security.crypto import decrypt_str
from virelo.services import coding_env


@pytest.mark.parametrize("name", ["API_URL", "_X", "token2", "a" * 64])
def test_names_accepted(name):
    assert coding_env.check_name(name) == name


@pytest.mark.parametrize(
    "name",
    ["", "2X", "A-B", "A B", "a" * 65, "PATH", "home", "LD_PRELOAD", "VIRELO_X", "sandbox_y", "VFS_ROOT"],
)
def test_names_refused(name):
    with pytest.raises(ValueError):
        coding_env.check_name(name)


@pytest.fixture
def master_key(tmp_path, monkeypatch):
    from virelo.config import get_settings
    from virelo.security import crypto

    (tmp_path / "master.key").write_text(base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("VIRELO_SECRETS_DIR", str(tmp_path))
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()
    yield
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()


def test_sealed_per_project_and_name(master_key):
    pid = uuid.uuid4()
    blob = coding_env.seal(pid, "TOKEN", "s3cret-value")
    assert b"s3cret" not in blob
    assert decrypt_str(blob, f"code-env:{pid}:TOKEN") == "s3cret-value"
    with pytest.raises(Exception):  # noqa: B017 - another project or name cannot open it
        decrypt_str(blob, f"code-env:{uuid.uuid4()}:TOKEN")
    with pytest.raises(Exception):  # noqa: B017
        decrypt_str(blob, f"code-env:{pid}:OTHER")


def test_mask_hides_secret_values_longest_first():
    env = coding_env.ProjectEnv(
        values={"A": "abcdef", "B": "abcdefgh", "C": "xy"}, secrets=["abcdef", "abcdefgh", "xy"]
    )
    assert env.mask("token=abcdefgh and abcdef, xy") == "token=**** and ****, xy"  # 2 characters: not masked


@pytest.mark.parametrize(
    "title, slug",
    [
        ("Fix the login bug", "fix-the-login-bug"),
        ("  ***  ", "session"),
        ("Ünïcödé!", "n-c-d"),
        ("a" * 80, "a" * 40),
    ],
)
def test_branch_slug(title, slug):
    assert _slug(title) == slug
