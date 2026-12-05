# SPDX-License-Identifier: AGPL-3.0-or-later
"""The provider kinds a workspace can configure, and how model choices are written down.

A model choice that crosses into a Temporal workflow is a plain string,
`byok:<kind>:<provider id>:<model name>` (a "model ref"). It is part of the workflow input, so a replay always
selects the same model; the key itself is never in it: an activity loads and decrypts the key when it sends
the request.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

REF_PREFIX = "byok:"


@dataclass(frozen=True)
class ProviderKind:
    kind: str
    label: str
    # Only OpenAI-compatible servers take a base URL; every other kind uses its SDK's own endpoint.
    needs_base_url: bool
    # OpenAI-compatible servers (a self-hosted vLLM, llama.cpp, Ollama, ...) may need no key at all.
    key_required: bool
    about: str
    # The provider's own API endpoint (empty: the URL the workspace entered). Set explicitly so that no
    # environment variable of the worker (OPENAI_BASE_URL, ...) can redirect a request elsewhere.
    endpoint: str = ""


KINDS: dict[str, ProviderKind] = {
    k.kind: k
    for k in (
        ProviderKind(
            "openai_compatible",
            "OpenAI-compatible server",
            True,
            False,
            "Any server that speaks the OpenAI Chat Completions API at a base URL you enter: a self-hosted "
            "vLLM, llama.cpp or Ollama, or a hosted service.",
        ),
        ProviderKind(
            "openai", "OpenAI", False, True, "OpenAI's API (Chat Completions).", "https://api.openai.com/v1"
        ),
        ProviderKind(
            "anthropic", "Anthropic", False, True, "Anthropic's Claude API.", "https://api.anthropic.com"
        ),
        ProviderKind(
            "google",
            "Google Gemini",
            False,
            True,
            "Google's Gemini API (Google AI Studio key).",
            "https://generativelanguage.googleapis.com",
        ),
        ProviderKind("mistral", "Mistral AI", False, True, "Mistral AI's API.", "https://api.mistral.ai"),
        ProviderKind(
            "openrouter",
            "OpenRouter",
            False,
            True,
            "OpenRouter, a router to many hosted models.",
            "https://openrouter.ai/api/v1",
        ),
    )
}
ALL_KINDS: tuple[str, ...] = tuple(KINDS)


@dataclass(frozen=True)
class ModelRef:
    kind: str
    provider_id: uuid.UUID
    model: str

    def __str__(self) -> str:
        return f"{REF_PREFIX}{self.kind}:{self.provider_id}:{self.model}"


def make_ref(kind: str, provider_id: uuid.UUID | str, model: str) -> str:
    return str(ModelRef(kind, uuid.UUID(str(provider_id)), model))


def is_ref(value: str | None) -> bool:
    return bool(value) and str(value).startswith(REF_PREFIX)


def parse_ref(ref: str) -> ModelRef:
    """`byok:<kind>:<uuid>:<model>`. Model names may themselves contain ':' (`llama3:8b`)."""
    if not is_ref(ref):
        raise ValueError("not an external model reference")
    parts = ref.removeprefix(REF_PREFIX).split(":", 2)
    if len(parts) != 3 or parts[0] not in KINDS or not parts[2]:
        raise ValueError("malformed external model reference")
    return ModelRef(parts[0], uuid.UUID(parts[1]), parts[2])


def usage_label(kind: str, model: str) -> str:
    """How usage records name an external model: `ext:<kind>:<model>` (the local model keeps its own name)."""
    return f"ext:{kind}:{model}"[:200]


def split_usage(tokens: int, by_model: dict | None, local_name: str) -> list[tuple[str, int]]:
    """Usage records for one run: each external model's tokens under its label, the remainder under the local
    model. A run without external usage gets one row for the local model, even with zero tokens (as before)."""
    ext = {str(k): int(v) for k, v in (by_model or {}).items() if int(v or 0) > 0}
    local = max(0, int(tokens) - sum(ext.values()))
    return [*ext.items(), *([(local_name, local)] if local or not ext else [])]


def check_model_name(kind: str, name: str) -> str:
    """A model name as the provider expects it, or ValueError with a user-facing message."""
    n = name.strip()
    if not n or len(n) > 200 or any(c.isspace() for c in n) or n.startswith("byok:"):
        raise ValueError(f"'{name[:60]}' is not a valid model name.")
    if kind == "openrouter" and "/" not in n.strip("/"):
        raise ValueError(
            f"OpenRouter model names include the upstream provider, for example 'vendor/{n}', not '{n}'."
        )
    return n


def key_hint(key: str) -> str:
    """The last four characters, for recognising a key without revealing it ("" for short or no keys)."""
    key = key.strip()
    return f"…{key[-4:]}" if len(key) >= 12 else ""


def key_purpose(workspace_id: uuid.UUID | str, provider_id: uuid.UUID | str) -> str:
    """The encryption purpose: a ciphertext copied to another provider or workspace does not decrypt."""
    return f"ext-ai-key:{workspace_id}:{provider_id}"
