# SPDX-License-Identifier: AGPL-3.0-or-later
"""Incident lifecycle: opening, de-duplicated updates, bounded restarts, escalation, auto-resolution."""

from __future__ import annotations

from virelo.ops.checks import Observation
from virelo.ops.incidents import IncidentState, covered, step
from virelo.ops.settings import OpsSettings

S = OpsSettings(ops_restart_after_failures=2, ops_max_restarts_per_incident=3, ops_resolve_after_ok=2)


def obs(status="critical", summary="down", service="api"):
    return Observation("service:api", "service", status, summary, "Service api", service=service)


def run(seq, s=S, **kw):
    """Feed a sequence of observations; return the list of steps."""
    state, out = None, []
    for o in seq:
        st = step(state, o, s, **kw)
        out.append(st)
        state = None if st.resolved else st.state
    return out


def test_healthy_component_never_opens_anything():
    assert step(None, obs("ok"), S).state is None
    assert step(None, obs("unknown"), S).state is None


def test_open_then_quiet_updates():
    steps = run([obs("warning", "slow")] * 4)
    assert steps[0].opened and steps[0].events == [("opened", "slow")]
    assert all(not s.events for s in steps[1:])  # same summary: no timeline spam
    assert steps[-1].state.observation_count == 4


def test_summary_change_is_recorded():
    steps = run([obs("warning", "a"), obs("warning", "b")])
    assert steps[1].events == [("observation", "b")]


def test_severity_only_goes_up_and_is_flagged():
    steps = run(
        [obs("warning", "x", service=""), obs("critical", "y", service=""), obs("warning", "z", service="")]
    )
    assert steps[1].severity_raised and steps[1].state.severity == "critical"
    assert steps[2].state.severity == "critical" and not steps[2].severity_raised


def test_restart_after_consecutive_failures_and_cap_then_escalate():
    steps = run([obs()] * 12)
    restarts = [i for i, s in enumerate(steps) if s.restart]
    # 2nd failure -> restart; the streak resets so each further restart needs 2 more failures; max 3.
    assert restarts == [1, 3, 5]
    esc = [i for i, s in enumerate(steps) if s.needs_human]
    assert esc == [7]
    assert steps[7].state.escalated and any(k == "escalated" for k, _ in steps[7].events)
    assert not any(s.restart or s.needs_human for s in steps[8:])  # no loop after escalation


def test_no_restart_without_a_restartable_service_or_for_warnings():
    assert not any(s.restart for s in run([obs(service="")] * 6))
    assert not any(s.restart for s in run([obs("warning")] * 6))
    assert not any(s.restart for s in run([obs()] * 6, s=OpsSettings(ops_auto_restart=False)))


def test_maintenance_window_suppresses_restarts_with_one_note():
    steps = run([obs()] * 5, restarts_suppressed=True)
    assert not any(s.restart for s in steps)
    notes = [e for s in steps for e in s.events if e[0] == "note"]
    assert len(notes) == 1 and "maintenance" in notes[0][1]


def test_auto_resolve_after_consecutive_healthy_checks():
    steps = run([obs(), obs("ok", "healthy"), obs("ok", "healthy")])
    assert not steps[1].resolved and steps[1].events == [("observation", "Healthy: healthy")]
    assert steps[2].resolved and steps[2].events[0][0] == "resolved"


def test_flapping_does_not_resolve():
    steps = run([obs(), obs("ok"), obs(), obs("ok"), obs()])
    assert not any(s.resolved for s in steps) and steps[-1].state.healthy_streak == 0


def test_unknown_changes_nothing():
    state = IncidentState("critical", "down", failure_streak=1)
    st = step(state, obs("unknown", "starting"), S)
    assert st.state == state and not st.events and not st.restart


def test_maintenance_coverage():
    o = Observation("endpoint:llm", "endpoint", "critical", "x", service="llm")
    assert covered([], o)
    assert covered(["llm"], o) and covered(["endpoint:llm"], o)
    assert not covered(["api", "service:llm"], o)


def test_cooldown_after_a_restart_for_a_related_incident():
    steps = run([obs()] * 4, cooling_down=True)
    assert not any(s.restart or s.needs_human for s in steps)
    assert steps[-1].state.restart_attempts == 0 and steps[-1].state.failure_streak == 4
