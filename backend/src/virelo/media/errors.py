# SPDX-License-Identifier: AGPL-3.0-or-later
"""Errors raised by the media clients.

`retryable` tells a Temporal activity whether to let Temporal retry (service down, timeout) or to fail the
workflow at once (bad parameters, a workflow the server rejects).
"""

from __future__ import annotations


class MediaError(Exception):
    retryable: bool = False

    def __init__(self, message: str, *, retryable: bool | None = None, status: int | None = None) -> None:
        super().__init__(message)
        if retryable is not None:
            self.retryable = retryable
        self.status = status


class MediaUnavailable(MediaError):
    """The service could not be reached, or answered 5xx / 503 while loading."""

    retryable = True


class MediaTimeout(MediaError):
    """The job did not finish within the allowed time."""

    retryable = True


def is_retryable_status(status: int) -> bool:
    return status >= 500 or status in (408, 429)
