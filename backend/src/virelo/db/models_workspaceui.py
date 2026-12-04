# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workspace experience: invitations by email.

An owner or admin can invite someone who has no account yet (or who would rather accept than be added). The
invitation names an email address and a role. Once that person has an active account with the same verified
email, they see the invitation and can accept it, which makes them a member. Row-level security lets
workspace managers see their workspace's invitations and the invitee see invitations addressed to them; the
membership insert on acceptance is allowed by a database policy that requires a matching pending invitation.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, WorkspaceRole, _enum, new_id

INVITE_STATUSES = ("pending", "accepted", "declined", "revoked")


class WorkspaceInvitation(Base):
    __tablename__ = "workspace_invitations"
    __table_args__ = (Index("workspace_invitations_ws_idx", "workspace_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    # Copied at creation: the invitee is not a member yet, so row-level security hides the workspace itself.
    workspace_name: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(320))
    role: Mapped[WorkspaceRole] = mapped_column(_enum(WorkspaceRole, "workspace_role"))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    invited_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
