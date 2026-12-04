# SPDX-License-Identifier: AGPL-3.0-or-later
"""Social media: connected accounts, composing, scheduling, approvals, publishing and engagement.

Importing this package registers the social event types (for webhooks) and notification types.
"""

from __future__ import annotations

from virelo.collab import notifications as _notifications
from virelo.services import events as _events

_events.EVENT_TYPES.setdefault(
    "social.post.published", "A scheduled social post was published to an account (or completed as a dry run)"
)
_events.EVENT_TYPES.setdefault(
    "social.post.failed", "Publishing a social post to an account failed after its retries"
)

for _t in (
    _notifications.NotificationType(
        "social_approval",
        "Social posts to approve",
        "A social post in a workspace you manage is waiting for your approval.",
        True,
        True,
    ),
    _notifications.NotificationType(
        "social_review",
        "Approval decisions",
        "Your social post was approved or sent back.",
        True,
        False,
    ),
    _notifications.NotificationType(
        "social_failed",
        "Failed social posts",
        "A social post you scheduled could not be published, or an account needs reconnecting.",
        True,
        True,
    ),
):
    _notifications.TYPES.setdefault(_t.key, _t)
