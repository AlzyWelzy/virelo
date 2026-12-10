# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the CLI keeps its keys: the operating system's keychain (macOS Keychain, Windows Credential Manager,
the Secret Service on Linux desktops), or, where there is none (a server without a desktop session), the CLI
config file, readable by the current user only.

Two keys, each per server URL:

- the **models key** (`virelo connect`), for coding tools and editors: looked up in VIRELO_INFERENCE_KEY, the
  keychain, then the config file's `inference_key`. The CLI's own model commands (`virelo models`, `virelo test`,
  `virelo acp`) also fall back to VIRELO_API_KEY and the account key, which the gateway accepts as well; what is
  handed to other tools (`virelo connect --print-key`, `virelo connect TOOL`) never does;
- the **account key** (`virelo login`), for everything else the CLI does: looked up in VIRELO_API_KEY, the
  keychain (entry "<url> account"), then the config file's `api_key`.

Keys are never printed, except by `virelo connect --print-key`, which tools call to read the models key.
"""

from __future__ import annotations

import os
from typing import Any

from virelo._core import load_config, save_config

SERVICE = "virelo"


def _keyring() -> Any | None:
    try:
        import keyring
        from keyring.backends import fail
    except Exception:  # not installed, or a broken backend configuration
        return None
    try:
        if isinstance(keyring.get_keyring(), fail.Keyring):
            return None
    except Exception:
        return None
    return keyring


def store(base_url: str, key: str) -> str:
    """Save the model key for base_url. Returns where it went: 'keychain' or the config file's path."""
    cfg = load_config()
    kr = _keyring()
    if kr is not None:
        try:
            kr.set_password(SERVICE, base_url, key)
            cfg.pop("inference_key", None)
            save_config({**cfg, "gateway_url": base_url, "inference_key_store": "keychain"})
            return "keychain"
        except Exception:
            pass  # locked or unavailable keychain: fall back to the file
    path = save_config({**cfg, "gateway_url": base_url, "inference_key": key, "inference_key_store": "file"})
    return str(path)


def load(base_url: str | None = None, *, models_only: bool = False) -> tuple[str | None, str | None]:
    """(base_url, key) for the model gateway, or None for what is not configured.

    With models_only, never the account key (nor VIRELO_API_KEY): for keys handed to other programs."""
    cfg = load_config()
    url = base_url or os.environ.get("VIRELO_BASE_URL") or cfg.get("gateway_url") or cfg.get("base_url")
    if key := os.environ.get("VIRELO_INFERENCE_KEY") or (not models_only and os.environ.get("VIRELO_API_KEY")):
        return url, key
    if url and cfg.get("inference_key_store") == "keychain" and (kr := _keyring()) is not None:
        try:
            if key := kr.get_password(SERVICE, url):
                return url, key
        except Exception:
            pass
    if models_only:
        return url, cfg.get("inference_key")
    return url, cfg.get("inference_key") or account_key(url)


def models_source() -> str | None:
    """Where the models key comes from (for `virelo status`), or None when there is none. Never the key."""
    cfg = load_config()
    if os.environ.get("VIRELO_INFERENCE_KEY"):
        return "the VIRELO_INFERENCE_KEY variable"
    if os.environ.get("VIRELO_API_KEY"):
        return "the VIRELO_API_KEY variable"
    if cfg.get("inference_key_store") == "keychain":
        return "the system keychain"
    if cfg.get("inference_key"):
        return "the CLI config file"
    if account_source():
        return "the account key (virelo login)"
    return None


def forget(base_url: str) -> None:
    cfg = load_config()
    if (kr := _keyring()) is not None:
        try:
            kr.delete_password(SERVICE, base_url)
        except Exception:
            pass
    for k in ("inference_key", "inference_key_store", "gateway_url"):
        cfg.pop(k, None)
    save_config(cfg)


# ---------------------------------------------------------------------------- the account key


def _account_entry(base_url: str) -> str:
    return f"{base_url} account"


def store_account(base_url: str, key: str, extra: dict[str, Any] | None = None) -> str:
    """Save the account key for base_url (it becomes the CLI's server). Returns 'keychain' or the config path."""
    cfg = {**load_config(), **(extra or {}), "base_url": base_url}
    kr = _keyring()
    if kr is not None:
        try:
            kr.set_password(SERVICE, _account_entry(base_url), key)
            cfg.pop("api_key", None)
            save_config({**cfg, "api_key_store": "keychain"})
            return "keychain"
        except Exception:
            pass
    return str(save_config({**cfg, "api_key": key, "api_key_store": "file"}))


def account_key(base_url: str | None) -> str | None:
    """The saved account key for base_url (keychain, then config file); not the environment."""
    cfg = load_config()
    if base_url and cfg.get("api_key_store") == "keychain" and (kr := _keyring()) is not None:
        try:
            if key := kr.get_password(SERVICE, _account_entry(base_url)):
                return key
        except Exception:
            pass
    return cfg.get("api_key")


def account_source() -> str | None:
    cfg = load_config()
    if os.environ.get("VIRELO_API_KEY"):
        return "the VIRELO_API_KEY variable"
    if cfg.get("api_key_store") == "keychain":
        return "the system keychain"
    if cfg.get("api_key"):
        return "the CLI config file"
    return None


def forget_account(base_url: str) -> None:
    cfg = load_config()
    if (kr := _keyring()) is not None:
        try:
            kr.delete_password(SERVICE, _account_entry(base_url))
        except Exception:
            pass
    for k in ("api_key", "api_key_store"):
        cfg.pop(k, None)
    save_config(cfg)
