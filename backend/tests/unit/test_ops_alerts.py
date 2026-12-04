# SPDX-License-Identifier: AGPL-3.0-or-later
"""Alert de-duplication, reminders, escalation, resolution notices and the hourly cap."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from virelo.ops.alerts import DueAlert, IncidentView, due_alerts, render
from virelo.ops.settings import OpsSettings

S = OpsSettings(ops_alert_reminder_h=6, ops_alert_max_per_hour=10)
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def inc(i="1", severity="critical", status="open", escalated=False, suppressed=False):
    return IncidentView(i, severity, status, escalated, "Service api: down", "service:api", "api", suppressed)


def keys(alerts):
    return [(a.key, a.kind) for a in alerts]


def test_critical_sent_once_then_reminders():
    assert keys(due_alerts([inc()], {}, NOW, S, 0)) == [("incident:1:critical", "opened")]
    sent = {"incident:1:critical": NOW - timedelta(hours=1)}
    assert due_alerts([inc()], sent, NOW, S, 0) == []
    sent = {"incident:1:critical": NOW - timedelta(hours=7)}
    assert keys(due_alerts([inc()], sent, NOW, S, 0)) == [("incident:1:critical", "reminder")]


def test_warnings_are_in_app_only_by_default():
    assert due_alerts([inc(severity="warning")], {}, NOW, S, 0) == []
    s = OpsSettings(ops_alert_email_warnings=True)
    assert keys(due_alerts([inc(severity="warning")], {}, NOW, s, 0)) == [("incident:1:warning", "opened")]


def test_raised_to_critical_alerts_again():
    sent = {"incident:1:warning": NOW}
    s = OpsSettings(ops_alert_email_warnings=True)
    assert keys(due_alerts([inc()], sent, NOW, s, 0)) == [("incident:1:critical", "opened")]


def test_escalation_once():
    sent = {"incident:1:critical": NOW}
    assert keys(due_alerts([inc(escalated=True)], sent, NOW, S, 0)) == [("incident:1:escalated", "escalated")]
    sent["incident:1:escalated"] = NOW
    assert due_alerts([inc(escalated=True)], sent, NOW, S, 0) == []


def test_resolution_notice_only_for_emailed_incidents():
    assert due_alerts([inc(status="resolved")], {}, NOW, S, 0) == []
    sent = {"incident:1:critical": NOW - timedelta(minutes=5)}
    assert keys(due_alerts([inc(status="resolved")], sent, NOW, S, 0)) == [
        ("incident:1:resolved", "resolved")
    ]
    sent["incident:1:resolved"] = NOW
    assert due_alerts([inc(status="resolved")], sent, NOW, S, 0) == []


def test_maintenance_suppression():
    assert due_alerts([inc(suppressed=True)], {}, NOW, S, 0) == []


def test_hourly_cap_keeps_most_important_first():
    many = [inc(str(i), severity="critical") for i in range(20)] + [inc("esc", escalated=True)]
    out = due_alerts(many, {}, NOW, S, sent_last_hour=7)
    assert len(out) == 3 and out[0].kind == "escalated"
    assert due_alerts(many, {}, NOW, S, sent_last_hour=10) == []


def test_render_has_link_and_analysis():
    i = SimpleNamespace(
        id="abc",
        severity="critical",
        status="open",
        title="Service api: down",
        component="service:api",
        summary="running but failing its health check",
        opened_at=NOW,
        analysis={"summary": "The API cannot reach Postgres.", "suggested_fix": "Check postgres logs."},
    )
    subject, body = render(
        DueAlert("incident:abc:critical", "abc", "opened", "critical"), i, "https://v.example/"
    )
    assert subject == "[Virelo] CRITICAL Service api: down"
    assert "https://v.example/admin/incidents/abc" in body and "Check postgres logs." in body
    subject, _ = render(DueAlert("k", "abc", "resolved", "critical"), i, "https://v.example")
    assert subject.startswith("[Virelo] Resolved:")
