# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where `virelo connect` keeps the model key: the operating system's keychain (macOS Keychain, Windows
Credential Manager, the Secret Service on Linux desktops), or, where there is none (a server without a
desktop session), the CLI config file, readable by the current user only.

The key is looked up in this order: VIRELO_INFERENCE_KEY, the keychain, the config file's `inference_key`,
then the general `api_key` (`virelo configure`), which the model gateway accepts as well.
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


def load(base_url: str | None = None) -> tuple[str | None, str | None]:
    """(base_url, key) for the model gateway, or None for what is not configured."""
    cfg = load_config()
    url = base_url or os.environ.get("VIRELO_BASE_URL") or cfg.get("gateway_url") or cfg.get("base_url")
    if key := os.environ.get("VIRELO_INFERENCE_KEY") or os.environ.get("VIRELO_API_KEY"):
        return url, key
    if url and cfg.get("inference_key_store") == "keychain" and (kr := _keyring()) is not None:
        try:
            if key := kr.get_password(SERVICE, url):
                return url, key
        except Exception:
            pass
    return url, cfg.get("inference_key") or cfg.get("api_key")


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
