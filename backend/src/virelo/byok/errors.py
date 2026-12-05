# SPDX-License-Identifier: AGPL-3.0-or-later
"""Provider errors as clear, safe messages.

A failing external request (wrong key, rate limit, timeout, unknown model) must end the run with a sentence a
person can act on, not a stack trace, and must never echo the key: some providers quote part of it in their
401 messages, so every message is scrubbed. Inside a Temporal activity the error is raised as a non-retryable
`ApplicationError` of type `ExternalModelError`: retrying a bad key or a quota for twenty minutes (the local
model's retry budget) helps nobody. The provider SDKs already retry transient failures a couple of times.
"""

from __future__ import annotations

import re

from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelAuthenticationError,
    ModelConnectionError,
    ModelContextWindowExceededError,
    ModelHTTPError,
    ModelNotFoundError,
    ModelQuotaExceededError,
    ModelRateLimitError,
    ModelRequestRejectedError,
    ModelRequestTimeout,
    ModelServerError,
    ModelTimeoutError,
    ModelUnavailableError,
)

ERROR_TYPE = "ExternalModelError"

# Anything that looks like an API key: sk-..., sk-ant-..., AIza..., long opaque tokens.
_KEYLIKE = re.compile(r"\b(sk-[A-Za-z0-9_\-*.]{6,}|AIza[0-9A-Za-z_\-]{10,}|[A-Za-z0-9_\-]{40,})")


class ExternalModelUnavailable(Exception):
    """The chosen external model cannot be used now (switched off, provider disabled, no key, ...)."""


def scrub(text: str, secret: str | None = None) -> str:
    if secret:
        text = text.replace(secret, "[key]")
        if len(secret) > 8:
            # Providers sometimes quote the start and end of a key ("sk-ab***wxyz").
            text = text.replace(secret[-4:], "****")
    return _KEYLIKE.sub("[redacted]", text)


def _body_message(e: ModelHTTPError) -> str:
    body = e.body
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict):
            msg = err.get("message") or err.get("detail") or ""
            return str(msg)[:300]
        if isinstance(err, str):
            return err[:300]
    if isinstance(body, str):
        return body[:300]
    return ""


def friendly(e: BaseException, provider: str = "The provider", secret: str | None = None) -> str:
    """One sentence describing what went wrong with an external request, safe to show and store."""
    detail = ""
    if isinstance(e, ModelHTTPError):
        detail = _body_message(e)
    if isinstance(e, ModelAuthenticationError) or (
        isinstance(e, ModelHTTPError) and e.status_code in (401, 403)
    ):
        msg = f"{provider} rejected the API key (HTTP {getattr(e, 'status_code', 401)}). Check the key in the workspace's AI provider settings."
    elif isinstance(e, ModelQuotaExceededError):
        msg = f"{provider} says the account's quota or credit is used up."
    elif isinstance(e, ModelRateLimitError) or (isinstance(e, ModelHTTPError) and e.status_code == 429):
        msg = f"{provider} is rate-limiting requests (HTTP 429). Wait a little and try again."
    elif isinstance(e, ModelNotFoundError) or (isinstance(e, ModelHTTPError) and e.status_code == 404):
        msg = f"{provider} does not know this model (HTTP 404). Check the model name."
    elif isinstance(e, ModelContextWindowExceededError):
        msg = "The conversation is too long for this model's context window. Start a new conversation."
    elif isinstance(e, ModelTimeoutError | ModelRequestTimeout | TimeoutError):
        msg = f"{provider} did not answer in time."
    elif isinstance(e, ModelConnectionError):
        msg = f"Could not connect to {provider}: {e}"
    elif isinstance(e, ModelUnavailableError | ModelServerError) or (
        isinstance(e, ModelHTTPError) and e.status_code >= 500
    ):
        msg = f"{provider} is unavailable right now (HTTP {getattr(e, 'status_code', 503)}). Try again later."
    elif isinstance(e, ModelRequestRejectedError):
        msg = f"{provider} refused the request (HTTP {getattr(e, 'status_code', 400)})."
    elif isinstance(e, ModelHTTPError):
        msg = f"{provider} returned HTTP {e.status_code}."
    elif isinstance(e, ModelAPIError):
        msg = f"{provider} request failed: {e}"
    else:
        msg = f"{provider} request failed: {type(e).__name__}: {e}"
    if detail and detail not in msg:
        msg = f"{msg} ({detail})"
    return scrub(msg, secret)[:1000]


def describe_failure(e: BaseException) -> str:
    """For a workflow's failure path: the message of an external-model error anywhere in the cause chain, else
    the usual `Type: message` (so failures of the local model read as before)."""
    seen: set[int] = set()
    cur: BaseException | None = e
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if getattr(cur, "type", None) == ERROR_TYPE and getattr(cur, "message", None):
            return str(cur.message)
        cur = getattr(cur, "cause", None) or cur.__cause__
    return f"{type(e).__name__}: {e}"
