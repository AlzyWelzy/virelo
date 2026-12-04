# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify incoming Virelo webhooks.

    from virelo.webhooks import construct_event

    event = construct_event(raw_body, request.headers["Virelo-Signature"], secret)

`raw_body` must be the exact bytes received (before any JSON parsing). The signature header is
`t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>." + body)>`; events older than `tolerance` seconds are
refused to stop replays. De-duplicate on `event.id`: a delivery can arrive more than once.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time

from virelo._core import VireloError
from virelo.models import Event

SIGNATURE_HEADER = "Virelo-Signature"
DEFAULT_TOLERANCE = 300


class WebhookSignatureError(VireloError):
    """The signature is missing, malformed, wrong or too old."""


def _parse(header: str) -> tuple[int, list[str]]:
    t: int | None = None
    sigs: list[str] = []
    for part in (header or "").split(","):
        k, _, v = part.strip().partition("=")
        if k == "t":
            if not (v.isascii() and v.isdigit()):
                raise WebhookSignatureError("Malformed timestamp in the signature header")
            t = int(v)
        elif k == "v1" and v:
            sigs.append(v)
    if t is None or not sigs:
        raise WebhookSignatureError("The signature header has no timestamp or no v1 signature")
    return t, sigs


def compute_signature(secret: str, body: bytes, timestamp: int) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def verify_signature(
    secret: str, body: bytes | str, header: str, *, tolerance: int = DEFAULT_TOLERANCE, now: float | None = None
) -> None:
    """Raise WebhookSignatureError unless `header` is a valid, fresh signature of `body`."""
    raw = body.encode() if isinstance(body, str) else bytes(body)
    t, sigs = _parse(header)
    current = time.time() if now is None else now
    if tolerance and abs(current - t) > tolerance:
        raise WebhookSignatureError("The signature timestamp is outside the tolerance (possible replay)")
    expected = compute_signature(secret, raw, t)
    # Compare bytes: hmac.compare_digest raises TypeError for non-ASCII str input.
    if not any(hmac.compare_digest(expected.encode(), s.encode("utf-8", "replace")) for s in sigs):
        raise WebhookSignatureError("The signature does not match")


def is_valid_signature(secret: str, body: bytes | str, header: str, *, tolerance: int = DEFAULT_TOLERANCE) -> bool:
    try:
        verify_signature(secret, body, header, tolerance=tolerance)
    except WebhookSignatureError:
        return False
    return True


def construct_event(body: bytes | str, header: str, secret: str, *, tolerance: int = DEFAULT_TOLERANCE) -> Event:
    """Verify the signature, then parse the event."""
    verify_signature(secret, body, header, tolerance=tolerance)
    return Event.from_dict(json.loads(body))
