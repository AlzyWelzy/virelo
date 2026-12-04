# SPDX-License-Identifier: AGPL-3.0-or-later
"""Alerts to superadmins, de-duplicated.

In-app: every open incident appears in the admin console (banner + Incidents page) as soon as it is opened.
Email (through the existing outbox and SendEmail workflow) goes out for:

* a critical incident, once when it opens (or is raised to critical), then a reminder every
  `ops_alert_reminder_h` hours while it stays open;
* warnings only if `ops_alert_email_warnings` is on;
* an escalation (automatic recovery exhausted) once;
* the resolution of an incident that was emailed about, once.

The same alerts optionally go to one administrator-configured webhook (ops/webhook.py: off by default,
URL stored encrypted, sent through the SSRF-safe transport, signed).

Each alert has a de-duplication key (ops_alerts); a global cap (`ops_alert_max_per_hour`) stops an
alert storm. Alerts for components covered by a maintenance window with `suppress_alerts` are held back.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from virelo.ops.settings import OpsSettings

log = logging.getLogger("virelo.ops")


@dataclass(frozen=True)
class IncidentView:
    id: str
    severity: str
    status: str
    escalated: bool
    title: str
    component: str
    service: str
    suppressed: bool = False


@dataclass(frozen=True)
class DueAlert:
    key: str
    incident_id: str
    kind: str  # opened | reminder | escalated | resolved
    severity: str


def due_alerts(
    incidents: list[IncidentView],
    sent: dict[str, datetime],
    now: datetime,
    s: OpsSettings,
    sent_last_hour: int,
) -> list[DueAlert]:
    """Pure decision: which alerts to send now. `sent` maps de-duplication key -> last sent time."""
    out: list[DueAlert] = []
    reminder = timedelta(hours=s.ops_alert_reminder_h)
    for inc in incidents:
        if inc.suppressed:
            continue
        if inc.status == "resolved":
            emailed = any(k in sent for k in (f"incident:{inc.id}:critical", f"incident:{inc.id}:warning"))
            if emailed and f"incident:{inc.id}:resolved" not in sent:
                out.append(DueAlert(f"incident:{inc.id}:resolved", inc.id, "resolved", inc.severity))
            continue
        if inc.severity == "critical" or s.ops_alert_email_warnings:
            key = f"incident:{inc.id}:{inc.severity}"
            last = sent.get(key)
            if last is None:
                out.append(DueAlert(key, inc.id, "opened", inc.severity))
            elif now - last >= reminder:
                out.append(DueAlert(key, inc.id, "reminder", inc.severity))
        if inc.escalated and f"incident:{inc.id}:escalated" not in sent:
            out.append(DueAlert(f"incident:{inc.id}:escalated", inc.id, "escalated", inc.severity))
    # Most important first, then cap.
    order = {"escalated": 0, "opened": 1, "resolved": 2, "reminder": 3}
    out.sort(key=lambda a: (a.severity != "critical", order[a.kind]))
    room = max(0, s.ops_alert_max_per_hour - sent_last_hour)
    return out[:room]


def render(alert: DueAlert, inc: Any, public_url: str) -> tuple[str, str]:
    word = {
        "opened": "",
        "reminder": "Still open: ",
        "escalated": "Needs attention: ",
        "resolved": "Resolved: ",
    }
    subject = f"[Virelo] {word[alert.kind]}{inc.severity.upper()} {inc.title}"[:300]
    if alert.kind == "resolved":
        subject = f"[Virelo] Resolved: {inc.title}"[:300]
    lines = [
        f"Component: {inc.component}",
        f"Severity: {inc.severity}",
        f"Status: {inc.status}",
        f"Opened: {inc.opened_at:%Y-%m-%d %H:%M UTC}",
        "",
        inc.summary,
    ]
    if alert.kind == "escalated":
        lines += ["", "Automatic recovery has stopped for this incident. Please look at it."]
    analysis = inc.analysis or {}
    if analysis.get("summary"):
        lines += ["", "Ops agent summary (local model, may be wrong):", analysis["summary"]]
        if analysis.get("suggested_fix"):
            lines += ["", "Suggested fix:", analysis["suggested_fix"]]
    lines += [
        "",
        f"Details: {public_url.rstrip('/')}/admin/incidents/{inc.id}",
        "",
        "Sent by the operations monitor of your own Virelo installation.",
    ]
    return subject, "\n".join(lines) + "\n"


async def send_due_alerts(s: OpsSettings) -> int:
    """Send what is due; returns the number of alerts sent. Emails go through the outbox."""
    from virelo.config import get_settings
    from virelo.db import db_session
    from virelo.db.models import User, UserStatus
    from virelo.db.models_ops import OpsAlert, OpsIncident, OpsIncidentEvent, OpsMaintenanceWindow
    from virelo.ops import webhook
    from virelo.ops.incidents import covered
    from virelo.services import email as email_service
    from virelo.temporal_client import start_email

    now = datetime.now(UTC)
    outbox: list[str] = []
    hooks: list[tuple[Any, dict[str, Any]]] = []  # (incident id, payload)
    hook_cfg: dict[str, Any] = {}
    hook_secret: dict[str, Any] = {}
    sent_n = 0
    async with db_session(is_admin=True) as sess:
        rows = (
            await sess.scalars(
                select(OpsIncident).where(
                    (OpsIncident.status == "open")
                    | (
                        (OpsIncident.status == "resolved")
                        & (OpsIncident.resolved_at > now - timedelta(days=1))
                    )
                )
            )
        ).all()
        if not rows:
            return 0
        windows = (
            await sess.scalars(
                select(OpsMaintenanceWindow).where(
                    OpsMaintenanceWindow.starts_at <= now,
                    OpsMaintenanceWindow.ends_at > now,
                    OpsMaintenanceWindow.suppress_alerts.is_(True),
                )
            )
        ).all()

        def suppressed(r: OpsIncident) -> bool:
            from virelo.ops.checks import Observation

            o = Observation(r.component, r.category, r.severity, r.summary, service=r.service)
            return any(covered(list(w.components or []), o) for w in windows)

        views = [
            IncidentView(
                str(r.id), r.severity, r.status, r.escalated, r.title, r.component, r.service, suppressed(r)
            )
            for r in rows
        ]
        by_id = {str(r.id): r for r in rows}
        sent_rows = (
            await sess.scalars(select(OpsAlert).where(OpsAlert.incident_id.in_([r.id for r in rows])))
        ).all()
        sent = {a.dedup_key: a.last_sent_at for a in sent_rows}
        existing = {a.dedup_key: a for a in sent_rows}
        last_hour = await sess.scalar(
            select(func.count()).select_from(OpsAlert).where(OpsAlert.last_sent_at > now - timedelta(hours=1))
        )
        due = due_alerts(views, sent, now, s, int(last_hour or 0))
        if not due:
            return 0
        admins = []
        if s.ops_alert_email:
            admins = (
                await sess.scalars(
                    select(User.email).where(User.is_superadmin.is_(True), User.status == UserStatus.active)
                )
            ).all()
        try:
            hook_cfg, hook_secret = await webhook.load(sess)
        except Exception:  # unreadable secret (e.g. rotated master key): email still goes out
            log.warning("could not read the alert webhook settings", exc_info=True)
        hook_on = bool(hook_cfg.get("enabled") and hook_secret.get("url"))
        public = get_settings().public_url
        for a in due:
            inc = by_id[a.incident_id]
            subject, body = render(a, inc, public)
            for to in admins:
                outbox.append(str(await email_service.enqueue(sess, to, subject, body)))
            if hook_on:
                hooks.append(
                    (
                        inc.id,
                        webhook.build_body(
                            hook_cfg.get("format", "json"),
                            a.kind,
                            subject,
                            body,
                            {
                                "id": str(inc.id),
                                "component": inc.component,
                                "severity": inc.severity,
                                "status": inc.status,
                                "title": inc.title,
                                "summary": inc.summary,
                                "escalated": inc.escalated,
                                "opened_at": inc.opened_at.isoformat() if inc.opened_at else None,
                                "url": f"{public.rstrip('/')}/admin/incidents/{inc.id}",
                            },
                        ),
                    )
                )
            row = existing.get(a.key)
            if row is None:
                sess.add(
                    OpsAlert(
                        dedup_key=a.key,
                        incident_id=inc.id,
                        severity=a.severity,
                        subject=subject,
                        first_sent_at=now,
                        last_sent_at=now,
                        send_count=1,
                        recipients=len(admins),
                    )
                )
            else:
                row.last_sent_at, row.send_count, row.recipients = now, row.send_count + 1, len(admins)
            how = (
                f"emailed to {len(admins)} administrator(s)" if admins else "shown in the admin console only"
            )
            if hook_on:
                how += "; sent to the alert webhook"
            sess.add(
                OpsIncidentEvent(
                    incident_id=inc.id,
                    at=now,
                    kind="alert",
                    message=f"Alert ({a.kind}) {how}.",
                    data={"key": a.key},
                )
            )
            sent_n += 1
    for oid in outbox:
        try:
            await start_email(oid)
        except Exception:  # stays in the outbox, visible to administrators
            log.warning("could not queue alert email %s; it stays in the outbox", oid, exc_info=True)
    if hooks:
        await deliver_webhooks(hooks, hook_secret)
    return sent_n


async def deliver_webhooks(hooks: list[tuple[Any, dict[str, Any]]], secret: dict[str, Any]) -> None:
    """Send each payload once (SSRF-safe, signed) and record failures in the incident timeline."""
    import asyncio

    from virelo.db import db_session
    from virelo.db.models_ops import OpsIncidentEvent
    from virelo.ops import webhook

    url, key = str(secret["url"]), str(secret.get("signing_secret", ""))
    # In parallel: the hourly cap bounds the count, each send is bounded by webhook.DEADLINE_S.
    results = await asyncio.gather(*[webhook.send(url, key, payload) for _, payload in hooks])
    failures = []
    for (incident_id, _), r in zip(hooks, results, strict=True):
        if not r.ok:
            log.warning("alert webhook failed: %s", r.error)
            failures.append((incident_id, r.error))
    if failures:
        async with db_session(is_admin=True) as sess:
            for incident_id, err in failures:
                sess.add(
                    OpsIncidentEvent(
                        incident_id=incident_id,
                        kind="alert",
                        message=f"The alert webhook could not be reached: {err}",
                        data={"webhook": "failed"},
                    )
                )
