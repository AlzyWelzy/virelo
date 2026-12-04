# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-run dependencies handed to agent tools. Serialisable, because tools run as Temporal activities."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ChatDeps:
    user_id: str
    workspace_id: str
