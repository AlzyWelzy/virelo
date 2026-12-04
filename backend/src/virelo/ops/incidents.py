# SPDX-License-Identifier: AGPL-3.0-or-later
"""Incident lifecycle.

`step()` is the whole policy for one component and one check, as a pure function:

* a warning/critical observation opens an incident (one open incident per component) or updates it;
  the severity only goes up while it is open;
* a critical observation that names a restartable service asks for a restart once it has failed
  `ops_restart_after_failures` consecutive checks, at most `ops_max_restarts_per_incident` times; after that
  the incident is escalated to a human instead (bounded retries, no restart loops);
* `ops_resolve_after_ok` consecutive healthy checks resolve it automatically;
* `unknown` changes nothing.

`apply_cycle()` runs it for every observation inside one administrator transaction and records component
status, status history, incident timelines and the job-admission state (D-11).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select

from virelo.ops.checks import RANK, Observation
from virelo.ops.settings import OpsSettings

MAX_ANALYSES_PER_CYCLE = 2


@dataclass
class IncidentState:
    severity: str
    summary: str
    failure_streak: int = 0
    healthy_streak: int = 0
    observation_count: int = 0
    restart_attempts: int = 0
    escalated: bool = False


@dataclass
class Step:
    state: IncidentState | None
    events: list[tuple[str, str]] = field(default_factory=list)
    opened: bool = False
    resolved: bool = False
    severity_raised: bool = False
    restart: bool = False
    needs_human: bool = False


def step(
    inc: IncidentState | None,
    obs: Observation,
    s: OpsSettings,
    *,
    restarts_suppressed: bool = False,
    cooling_down: bool = False,
) -> Step:
    if obs.status == "unknown":
        return Step(inc)
    if obs.status == "ok":
        if inc is None:
            return Step(None)
        new = replace(inc, healthy_streak=inc.healthy_streak + 1, failure_streak=0)
        if new.healthy_streak >= s.ops_resolve_after_ok:
            return Step(
                new,
                [("resolved", f"Healthy again for {new.healthy_streak} consecutive checks: {obs.summary}")],
                resolved=True,
            )
        events = [("observation", f"Healthy: {obs.summary}")] if inc.healthy_streak == 0 else []
        return Step(new, events)

    # warning or critical
    if inc is None:
        new = IncidentState(severity=obs.status, summary=obs.summary, failure_streak=1, observation_count=1)
        out = Step(new, [("opened", obs.summary)], opened=True)
    else:
        new = replace(
            inc,
            failure_streak=inc.failure_streak + 1,
            healthy_streak=0,
            observation_count=inc.observation_count + 1,
            summary=obs.summary,
        )
        out = Step(new)
        if RANK[obs.status] > RANK[inc.severity]:
            new.severity = obs.status
            out.severity_raised = True
            out.events.append(("escalated", f"Severity raised to {obs.status}: {obs.summary}"))
        elif obs.summary != inc.summary or inc.healthy_streak:
            out.events.append(("observation", obs.summary))

    # `cooling_down`: the same service was restarted moments ago (e.g. for a related incident such as its
    # health endpoint); wait for that restart to take effect instead of restarting it again.
    wants_restart = obs.status == "critical" and bool(obs.service) and s.ops_auto_restart and not cooling_down
    if wants_restart and not new.escalated and new.failure_streak >= s.ops_restart_after_failures:
        if restarts_suppressed:
            if new.failure_streak == s.ops_restart_after_failures:
                out.events.append(("note", "Automatic restart skipped: a maintenance window is active."))
        elif new.restart_attempts < s.ops_max_restarts_per_incident:
            out.restart = True
            new.restart_attempts += 1
            new.failure_streak = 0  # give the restarted service time before judging again
        else:
            new.escalated = True
            out.needs_human = True
            msg = (
                f"Still failing after {new.restart_attempts} automatic restarts; automatic recovery stops "
                "here so a crash loop is not hidden. An administrator needs to look at it."
            )
            out.events.append(("escalated", msg))
    return out


# ---------------------------------------------------------------------------- maintenance windows


def covered(window_components: list[str], obs: Observation) -> bool:
    if not window_components:
        return True
    names = {obs.component, obs.component.split(":", 1)[-1], obs.service}
    return bool(names & set(window_components))


# ---------------------------------------------------------------------------- database


@dataclass
class RestartRequest:
    incident_id: str
    service: str
    reason: str


@dataclass
class CycleResult:
    restarts: list[RestartRequest] = field(default_factory=list)
    analyze: list[str] = field(default_factory=list)
    open_by_severity: dict[str, int] = field(default_factory=dict)
    admission: dict[str, Any] = field(default_factory=dict)
    admission_changed: str = ""  # "" | paused | resumed


def _title(obs: Observation) -> str:
    return f"{obs.title or obs.component}: {obs.summary}"[:300]


async def apply_cycle(observations: list[Observation], disk_pct: float | None, s: OpsSettings) -> CycleResult:
    from virelo.db import db_session
    from virelo.db.models_ops import (
        OpsAction,
        OpsComponent,
        OpsIncident,
        OpsIncidentEvent,
        OpsMaintenanceWindow,
        OpsStatusChange,
    )
    from virelo.ops.admission import admission_state, set_admission
    from virelo.ops.checks import admission_decision
    from virelo.services.audit import audit

    now = datetime.now(UTC)
    result = CycleResult()
    async with db_session(is_admin=True) as sess:
        windows = (
            await sess.scalars(
                select(OpsMaintenanceWindow).where(
                    OpsMaintenanceWindow.starts_at <= now, OpsMaintenanceWindow.ends_at > now
                )
            )
        ).all()
        open_rows = {
            i.key: i
            for i in (
                await sess.scalars(select(OpsIncident).where(OpsIncident.status == "open").with_for_update())
            ).all()
        }
        comps = {c.component: c for c in (await sess.scalars(select(OpsComponent))).all()}
        recently_restarted = set(
            (
                await sess.scalars(
                    select(OpsAction.service).where(
                        OpsAction.at > now - timedelta(seconds=s.ops_restart_cooldown_s),
                        OpsAction.result.in_(["pending", "restarted"]),
                    )
                )
            ).all()
        )
        seen: set[str] = set()

        for obs in observations:
            seen.add(obs.component)
            # ---- component status and history
            c = comps.get(obs.component)
            if c is None:
                c = OpsComponent(
                    component=obs.component, category=obs.category, status=obs.status, changed_at=now
                )
                sess.add(c)
                comps[obs.component] = c
                if obs.status != "unknown":
                    sess.add(
                        OpsStatusChange(
                            component=obs.component,
                            category=obs.category,
                            at=now,
                            old_status="",
                            new_status=obs.status,
                            summary=obs.summary,
                        )
                    )
            elif c.status != obs.status:
                if obs.status != "unknown":
                    sess.add(
                        OpsStatusChange(
                            component=obs.component,
                            category=obs.category,
                            at=now,
                            old_status=c.status,
                            new_status=obs.status,
                            summary=obs.summary,
                        )
                    )
                c.changed_at = now
            c.category, c.status, c.summary = obs.category, obs.status, obs.summary[:2000]
            c.value, c.service, c.details, c.checked_at = obs.value, obs.service, obs.details, now

            # ---- incident
            row = open_rows.get(obs.component)
            maint = [w for w in windows if covered(list(w.components or []), obs)]
            state = (
                IncidentState(
                    row.severity,
                    row.summary,
                    row.failure_streak,
                    row.healthy_streak,
                    row.observation_count,
                    row.restart_attempts,
                    row.escalated,
                )
                if row
                else None
            )
            st = step(
                state,
                obs,
                s,
                restarts_suppressed=any(w.suppress_restarts for w in maint),
                cooling_down=obs.service in recently_restarted,
            )
            if st.state is None:
                continue
            if st.opened:
                row = OpsIncident(
                    id=uuid.uuid4(),
                    key=obs.component,
                    component=obs.component,
                    category=obs.category,
                    service=obs.service,
                    title=_title(obs),
                    severity=st.state.severity,
                    status="open",
                    summary=obs.summary[:4000],
                    details=obs.details,
                    opened_at=now,
                    updated_at=now,
                    last_seen_at=now,
                    in_maintenance=bool(maint),
                    analysis={},
                )
                sess.add(row)
                await sess.flush()
                open_rows[obs.component] = row
            assert row is not None
            row.severity, row.summary = st.state.severity, st.state.summary[:4000]
            row.failure_streak, row.healthy_streak = st.state.failure_streak, st.state.healthy_streak
            row.observation_count, row.restart_attempts = (
                st.state.observation_count,
                st.state.restart_attempts,
            )
            row.escalated = st.state.escalated
            row.in_maintenance = row.in_maintenance or bool(maint)
            if obs.status != "ok":
                row.last_seen_at, row.details = now, obs.details
                if obs.service:
                    row.service = obs.service
            if st.events:
                row.updated_at = now
            for kind, msg in st.events:
                sess.add(
                    OpsIncidentEvent(
                        incident_id=row.id,
                        at=now,
                        kind=kind,
                        message=msg[:4000],
                        data={"status": obs.status, "value": obs.value},
                    )
                )
            if st.resolved:
                row.status, row.resolved_at, row.resolution = "resolved", now, "auto"
                open_rows.pop(obs.component, None)
                await audit(
                    sess,
                    "ops.incident_resolved",
                    actor=None,
                    target_type="incident",
                    target_id=row.id,
                    component=obs.component,
                    resolution="auto",
                )
            if st.opened:
                await audit(
                    sess,
                    "ops.incident_opened",
                    actor=None,
                    target_type="incident",
                    target_id=row.id,
                    component=obs.component,
                    severity=row.severity,
                )
            if st.restart:
                recently_restarted.add(obs.service)
                result.restarts.append(
                    RestartRequest(str(row.id), obs.service, f"{obs.title}: {obs.summary}")
                )
            if (st.opened and row.severity == "critical") or (
                st.severity_raised and row.severity == "critical"
            ):
                result.analyze.append(str(row.id))

        # Incidents for components that are no longer observed at all (e.g. a service was removed).
        for key, row in list(open_rows.items()):
            if key not in seen and row.last_seen_at < now - timedelta(hours=1):
                row.status, row.resolved_at, row.resolution = "resolved", now, "auto"
                sess.add(
                    OpsIncidentEvent(
                        incident_id=row.id,
                        at=now,
                        kind="resolved",
                        message="No longer observed for an hour; closed automatically.",
                    )
                )
                await audit(
                    sess,
                    "ops.incident_resolved",
                    actor=None,
                    target_type="incident",
                    target_id=row.id,
                    component=key,
                    resolution="auto",
                    reason="no longer observed",
                )
                open_rows.pop(key)

        # Disk-based admission of new jobs (D-11).
        adm = await admission_state(sess)
        decision = admission_decision(disk_pct, bool(adm.get("paused")) and adm.get("source") == "disk", s)
        if decision is True and not adm.get("paused"):
            adm = await set_admission(
                sess, paused=True, source="disk", disk_pct=disk_pct, reason=f"data disk {disk_pct:.1f}% full"
            )
            await audit(
                sess,
                "ops.jobs_paused",
                actor=None,
                target_type="system",
                target_id="admission",
                disk_pct=round(disk_pct or 0, 1),
            )
            result.admission_changed = "paused"
            disk_inc = open_rows.get("disk:data")
            if disk_inc is not None:
                sess.add(
                    OpsIncidentEvent(
                        incident_id=disk_inc.id,
                        at=now,
                        kind="action",
                        message="Admission of new jobs paused until the disk is below "
                        f"{s.ops_disk_resume_pct:g}%.",
                    )
                )
        elif decision is False:
            adm = await set_admission(
                sess, paused=False, source="disk", disk_pct=disk_pct, reason=f"data disk {disk_pct:.1f}% full"
            )
            await audit(
                sess,
                "ops.jobs_resumed",
                actor=None,
                target_type="system",
                target_id="admission",
                disk_pct=round(disk_pct or 0, 1),
            )
            result.admission_changed = "resumed"
        result.admission = adm

        # History retention.
        await sess.execute(delete(OpsStatusChange).where(OpsStatusChange.at < now - timedelta(days=90)))

        # Bound the model work: during a wide outage only the first few new criticals are analysed
        # automatically (administrators can ask for the others from the console).
        result.analyze = result.analyze[:MAX_ANALYSES_PER_CYCLE]

        counts: dict[str, int] = {"warning": 0, "critical": 0}
        for row in open_rows.values():
            counts[row.severity] = counts.get(row.severity, 0) + 1
        result.open_by_severity = counts
    return result
