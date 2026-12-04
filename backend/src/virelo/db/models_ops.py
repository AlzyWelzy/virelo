# SPDX-License-Identifier: AGPL-3.0-or-later
"""Operations tables: incidents, component status and its history, recovery actions, alert de-duplication
and maintenance windows.

All of them are installation-wide (no workspace data) and readable and writable only in a verified
administrator context: the row-level security policies (migration ops_01) allow nothing else, so an ordinary
user's transaction sees no rows at all.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, new_id


def _now_col() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=sql_text("now()"))


class OpsIncident(Base):
    __tablename__ = "ops_incidents"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    key: Mapped[str] = mapped_column(String(200))  # one open incident per key (the component)
    component: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(30))
    service: Mapped[str] = mapped_column(String(60), default="")  # compose service, if one is implicated
    title: Mapped[str] = mapped_column(String(300))
    severity: Mapped[str] = mapped_column(String(20))  # warning | critical
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | resolved
    summary: Mapped[str] = mapped_column(Text, default="")
    details: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=sql_text("'{}'::jsonb"))
    opened_at: Mapped[datetime] = _now_col()
    updated_at: Mapped[datetime] = _now_col()
    last_seen_at: Mapped[datetime] = _now_col()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution: Mapped[str] = mapped_column(String(20), default="")  # auto | admin
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    failure_streak: Mapped[int] = mapped_column(Integer, default=0)
    healthy_streak: Mapped[int] = mapped_column(Integer, default=0)
    observation_count: Mapped[int] = mapped_column(Integer, default=0)
    restart_attempts: Mapped[int] = mapped_column(Integer, default=0)
    escalated: Mapped[bool] = mapped_column(Boolean, default=False)
    in_maintenance: Mapped[bool] = mapped_column(Boolean, default=False)
    # Plain-language summary and suggested fix written by the ops agent (local model).
    analysis: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=sql_text("'{}'::jsonb"))

    __table_args__ = (
        Index("ops_incidents_open_key", "key", unique=True, postgresql_where=sql_text("status = 'open'")),
        Index("ops_incidents_status_opened_idx", "status", "opened_at"),
    )


class OpsIncidentEvent(Base):
    """Timeline of an incident: observations, actions taken, alerts sent, analysis, resolution."""

    __tablename__ = "ops_incident_events"
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ops_incidents.id", ondelete="CASCADE"))
    at: Mapped[datetime] = _now_col()
    kind: Mapped[str] = mapped_column(
        String(30)
    )  # opened|observation|escalated|action|alert|analysis|note|resolved
    message: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=sql_text("'{}'::jsonb"))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (Index("ops_incident_events_incident_idx", "incident_id", "id"),)


class OpsComponent(Base):
    """Latest known state of every monitored component (service, endpoint, resource, queue, ...)."""

    __tablename__ = "ops_components"
    component: Mapped[str] = mapped_column(String(120), primary_key=True)
    category: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20))  # ok | warning | critical | unknown
    summary: Mapped[str] = mapped_column(Text, default="")
    value: Mapped[float | None] = mapped_column(Float)
    service: Mapped[str] = mapped_column(String(60), default="")
    details: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=sql_text("'{}'::jsonb"))
    checked_at: Mapped[datetime] = _now_col()
    changed_at: Mapped[datetime] = _now_col()


class OpsStatusChange(Base):
    """Status transitions of components: the service status history."""

    __tablename__ = "ops_status_changes"
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    component: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(30), default="")
    at: Mapped[datetime] = _now_col()
    old_status: Mapped[str] = mapped_column(String(20), default="")
    new_status: Mapped[str] = mapped_column(String(20))
    summary: Mapped[str] = mapped_column(Text, default="")

    __table_args__ = (
        Index("ops_status_changes_component_idx", "component", "at"),
        Index("ops_status_changes_at_idx", "at"),
    )


class OpsAction(Base):
    """Every remediation request made through the recovery service, automatic or by an administrator."""

    __tablename__ = "ops_actions"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    at: Mapped[datetime] = _now_col()
    action: Mapped[str] = mapped_column(String(30), default="restart")
    service: Mapped[str] = mapped_column(String(60))
    requested_by: Mapped[str] = mapped_column(String(80))  # auto | admin:<user id>
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    incident_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ops_incidents.id", ondelete="SET NULL"))
    reason: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[str] = mapped_column(
        String(30)
    )  # restarted|rate_limited|refused|not_found|error|unavailable
    message: Mapped[str] = mapped_column(Text, default="")

    __table_args__ = (Index("ops_actions_at_idx", "at"), Index("ops_actions_service_idx", "service", "at"))


class OpsAlert(Base):
    """De-duplication of alerts to administrators: one row per alert key, with when it was last sent."""

    __tablename__ = "ops_alerts"
    dedup_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ops_incidents.id", ondelete="CASCADE"))
    severity: Mapped[str] = mapped_column(String(20))
    subject: Mapped[str] = mapped_column(String(300), default="")
    first_sent_at: Mapped[datetime] = _now_col()
    last_sent_at: Mapped[datetime] = _now_col()
    send_count: Mapped[int] = mapped_column(Integer, default=1)
    recipients: Mapped[int] = mapped_column(Integer, default=0)


class OpsMaintenanceWindow(Base):
    """While a window is active, automatic restarts and alerts are suppressed (incidents are still recorded)."""

    __tablename__ = "ops_maintenance_windows"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(Text, default="")
    # Component names or compose services covered; empty = everything.
    components: Mapped[list[Any]] = mapped_column(default=list, server_default=sql_text("'[]'::jsonb"))
    suppress_restarts: Mapped[bool] = mapped_column(Boolean, default=True)
    suppress_alerts: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _now_col()

    __table_args__ = (Index("ops_maintenance_ends_idx", "ends_at"),)


OPS_TABLES = (
    "ops_incidents",
    "ops_incident_events",
    "ops_components",
    "ops_status_changes",
    "ops_actions",
    "ops_alerts",
    "ops_maintenance_windows",
)
