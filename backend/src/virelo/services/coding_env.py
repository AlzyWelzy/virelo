# SPDX-License-Identifier: AGPL-3.0-or-later
"""Project environment variables (docs/CODING_SESSIONS.md#environment-variables).

Values are encrypted at rest (purpose `code-env:<project>:<name>`) and are only decrypted to run a command, open a
terminal or run an agent's command in the project's sandbox. The API returns names, never values. Values marked
secret are replaced by `****` in the output of commands run through the API and by agents; a terminal shows
what the person types and runs, so it cannot hide them.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select

from virelo.db.models_coding import CodeProjectEnv
from virelo.security.crypto import decrypt_str, encrypt

log = logging.getLogger(__name__)
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
# The sandbox sets these itself, or they would change how every command runs.
RESERVED = {
    "HOME", "PATH", "PWD", "SHELL", "USER", "LOGNAME", "TERM", "LANG", "LC_ALL", "LD_PRELOAD", "LD_LIBRARY_PATH",
    "PYTHONPATH", "BASH_ENV", "ENV", "IFS", "VFS_ROOT", "VFS_TEMPLATES", "REPOINDEX_DB", "GIT_DIR",
    "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "PROCS_ROOT",
    "PROCS_DIR", "PROCS_LOG_MAX",
}  # fmt: skip
MAX_VARS = 30  # sandboxd takes at most 32 per command, and the file helpers set one of their own
MAX_VALUE = 8192  # sandboxd's limit per value
MIN_MASK = 4  # shorter secret values are not masked (they would hide ordinary text)


def check_name(name: str) -> str:
    if not NAME_RE.fullmatch(name or ""):
        raise ValueError("Use letters, digits and _ (not starting with a digit), at most 64 characters.")
    if name.upper() in RESERVED or name.upper().startswith(("VIRELO_", "SANDBOX_")):
        raise ValueError(f"{name} is set by the sandbox itself and cannot be changed.")
    return name


def _purpose(project_id: uuid.UUID, name: str) -> str:
    return f"code-env:{project_id}:{name}"


def seal(project_id: uuid.UUID, name: str, value: str) -> bytes:
    return encrypt(value, _purpose(project_id, name))


@dataclass
class ProjectEnv:
    values: dict[str, str] = field(default_factory=dict)
    secrets: list[str] = field(default_factory=list)

    def mask(self, text: str) -> str:
        for v in sorted(self.secrets, key=len, reverse=True):
            if v and len(v) >= MIN_MASK:
                text = text.replace(v, "****")
        return text


async def load(s, project_id: uuid.UUID) -> ProjectEnv:
    """The project's variables, decrypted (the session must be allowed to read the rows)."""
    rows = (await s.scalars(select(CodeProjectEnv).where(CodeProjectEnv.project_id == project_id))).all()
    env = ProjectEnv()
    for r in rows:
        try:
            v = decrypt_str(r.value_enc, _purpose(project_id, r.name))
        except Exception:  # a value sealed with a key that is gone: skip it rather than fail every command
            log.warning("project %s: variable %s could not be decrypted; left out", project_id, r.name)
            continue
        env.values[r.name] = v
        if r.secret:
            env.secrets.append(v)
    return env
