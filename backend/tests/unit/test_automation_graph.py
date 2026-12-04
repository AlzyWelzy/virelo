# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workflow graph validation, DAG scheduling semantics and the built-in templates."""

from __future__ import annotations

from typing import Any

import pytest

from virelo.automation import graph
from virelo.automation.engine import DagState
from virelo.automation.templates import TEMPLATES, summaries, template_graph

SPECIALISTS = {"research", "writer"}
KINDS = {"test.echo", "knowledge.ingest", "models.install"}


def n(id_: str, type_: str, **kw: Any) -> dict[str, Any]:
    extra = {k: kw.pop(k) for k in ("retries", "timeout_s", "continue_on_error", "for_each") if k in kw}
    return {"id": id_, "type": type_, "config": kw, **extra}


def e(src: str, dst: str, branch: str | None = None) -> dict[str, Any]:
    return {"id": f"{src}-{dst}-{branch}", "source": src, "target": dst, "branch": branch}


def check(nodes, edges):
    return graph.validate({"nodes": nodes, "edges": edges}, specialists=SPECIALISTS, job_kinds=KINDS)


def messages(problems) -> str:
    return " | ".join(p.message for p in problems)


START = n("start", "trigger.manual")


def test_valid_graph():
    g, problems = check(
        [
            START,
            n("t", "transform", template="Hi {{ trigger.input.name }}"),
            n("c", "condition", expression="len(nodes.t.output.text) > 3"),
            n("yes", "email.send", subject="s", body="{{ nodes.t.output.text }}"),
            n("no", "delay", amount=1, unit="seconds"),
        ],
        [e("start", "t"), e("t", "c"), e("c", "yes", "true"), e("c", "no", "false")],
    )
    assert problems == [] and g is not None
    assert graph.pick_trigger(g, "manual").id == "start"


@pytest.mark.parametrize(
    "nodes, edges, needle",
    [
        ([n("t", "transform", template="x")], [], "Add a trigger"),
        ([START, n("Bad-Id", "transform", template="x")], [e("start", "Bad-Id")], "Node ids"),
        ([START, START], [], "Duplicate node id"),
        ([START, n("x", "nope")], [e("start", "x")], "Unknown node type"),
        ([START, n("t", "transform", template="x", bogus=1)], [e("start", "t")], "Extra inputs"),
        ([START, n("t", "transform", template="{{ x")], [e("start", "t")], "syntax error"),
        ([START, n("c", "condition", expression="1 +")], [e("start", "c")], "position"),
        ([START, n("a", "agent.run", agent="hacker", prompt="p")], [e("start", "a")], "Unknown agent"),
        ([START, n("j", "job.submit", kind="models.install")], [e("start", "j")], "administrators"),
        ([START, n("j", "job.submit", kind="nope.kind")], [e("start", "j")], "Unknown job kind"),
        ([START, n("k", "knowledge.search", mode="search")], [e("start", "k")], "query is required"),
        ([n("s", "trigger.schedule", cron="* * * * *")], [], "at most every"),
        ([n("s", "trigger.schedule", cron="0 7 * * *", timezone="Nowhere/X")], [], "time zone"),
        (
            [n("s1", "trigger.schedule"), n("s2", "trigger.schedule")],
            [],
            "at most one",
        ),
        ([START, n("t", "transform", template="x")], [], "Not connected to a trigger"),
        (
            [START, n("a", "transform", template="x"), n("b", "transform", template="y")],
            [e("start", "a"), e("a", "b"), e("b", "a")],
            "has a loop",
        ),
        ([START, n("a", "transform", template="x")], [e("start", "a"), e("a", "start")], "incoming"),
        ([START, n("a", "transform", template="x")], [e("start", "a"), e("a", "a")], "itself"),
        ([START], [e("start", "ghost")], "does not exist"),
        (
            [START, n("c", "condition", expression="true"), n("t", "transform", template="x")],
            [e("start", "c"), e("c", "t")],
            "'true' or 'false'",
        ),
        ([START, n("t", "transform", template="x")], [e("start", "t", "true")], "has no branches"),
        ([START, n("d", "delay", amount=30, unit="days")], [e("start", "d")], "longer than allowed"),
        (
            [START, n("h", "http.request", url="https://x", headers={"Host": "evil"})],
            [e("start", "h")],
            "cannot be set",
        ),
        (
            [START, n("d", "delay", amount=1, for_each="[1, 2]")],
            [e("start", "d")],
            "cannot loop",
        ),
        ([START, n("t", "transform", template="x", timeout_s=999999)], [e("start", "t")], "capped"),
        (
            [START, n("ok", "approval", continue_on_error=True)],
            [e("start", "ok")],
            "cannot continue after failing",
        ),
        (
            [START, n("c", "condition", expression="true", continue_on_error=True)],
            [e("start", "c")],
            "cannot continue after failing",
        ),
        (
            [START, n("t", "transform", template="{{ secrets.TOKEN }}")],
            [e("start", "t")],
            "only be used in HTTP request",
        ),
        (
            [START, n("a", "agent.run", agent="assistant", prompt="Use {{ secrets['K'] }}")],
            [e("start", "a")],
            "only be used in HTTP request",
        ),
    ],
)
def test_problems(nodes, edges, needle):
    _, problems = check(nodes, edges)
    assert needle in messages(problems), messages(problems)


def test_unparseable_graph():
    g, problems = graph.validate({"nodes": "nope"}, specialists=SPECIALISTS, job_kinds=KINDS)
    assert g is None and problems


def test_size_limits(monkeypatch):
    monkeypatch.setattr(graph.limits(), "max_nodes", 3)
    nodes = [START] + [n(f"t{i}", "transform", template="x") for i in range(3)]
    _, problems = check(nodes, [e("start", f"t{i}") for i in range(3)])
    assert "at most 3 nodes" in messages(problems)


def test_defaults_and_caps():
    node = graph.NodeIn(id="x", type="http.request", config={"url": "https://x"}, retries=10, timeout_s=10**6)
    assert graph.retries(node) == graph.limits().max_retries
    assert graph.timeout_s(node) == graph.limits().max_node_timeout_s
    plain = graph.NodeIn(id="y", type="transform", config={"template": "x"})
    assert graph.retries(plain) == graph.NODE_TYPES["transform"].default_retries


def test_catalogue_covers_every_type():
    types = {c["type"] for c in graph.catalogue()}
    assert types == set(graph.NODE_TYPES)
    for t in (
        "trigger.manual",
        "trigger.schedule",
        "trigger.webhook",
        "agent.run",
        "tool.web_search",
        "tool.fetch_url",
        "knowledge.search",
        "job.submit",
        "condition",
        "transform",
        "http.request",
        "email.send",
        "notify",
        "approval",
        "delay",
    ):
        assert t in types


def test_pick_trigger():
    g, _ = check(
        [n("hook", "trigger.webhook"), n("s", "trigger.schedule"), n("t", "transform", template="x")],
        [e("hook", "t"), e("s", "t")],
    )
    assert graph.pick_trigger(g, "webhook").id == "hook"
    assert graph.pick_trigger(g, "schedule").id == "s"
    assert graph.pick_trigger(g, "test").id == "hook"  # no manual trigger: the first one
    assert graph.has_webhook(g)
    assert [x.id for x, _ in graph.schedule_nodes(g)] == ["s"]


# ---------------------------------------------------------------------------- DAG semantics


def dag(nodes, edges, trigger="start") -> DagState:
    g, problems = check(nodes, edges)
    assert not problems, messages(problems)
    return DagState(g, trigger)


def run_through(st: DagState, outcomes: dict[str, Any]) -> list[list[str]]:
    """Drive the state machine; outcomes map node -> branch, 'fail', or None (succeed)."""
    waves = []
    while ready := st.advance():
        waves.append(ready)
        for node in ready:
            st.start(node)
        for node in ready:
            o = outcomes.get(node)
            if o == "fail":
                st.fail(node)
            else:
                st.succeed(node, o)
        if any(st.status[x] == "failed" and x not in st.continued for x in ready):
            break
    return waves


def test_parallel_branches_join():
    st = dag(
        [
            START,
            n("a", "transform", template="a"),
            n("b", "transform", template="b"),
            n("j", "transform", template="j"),
        ],
        [e("start", "a"), e("start", "b"), e("a", "j"), e("b", "j")],
    )
    assert run_through(st, {}) == [["start"], ["a", "b"], ["j"]]
    assert st.finished()


def test_condition_skips_the_other_side_and_merge_still_runs():
    st = dag(
        [
            START,
            n("c", "condition", expression="true"),
            n("yes", "transform", template="y"),
            n("no", "transform", template="n"),
            n("after_no", "transform", template="n2"),
            n("merge", "transform", template="m"),
        ],
        [
            e("start", "c"),
            e("c", "yes", "true"),
            e("c", "no", "false"),
            e("no", "after_no"),
            e("yes", "merge"),
            e("after_no", "merge"),
        ],
    )
    waves = run_through(st, {"c": "true"})
    assert waves == [["start"], ["c"], ["yes"], ["merge"]]
    assert st.status["no"] == "skipped" and st.status["after_no"] == "skipped"
    assert st.finished()


def test_failure_stops_unless_continue_on_error():
    nodes = [START, n("a", "transform", template="a"), n("b", "transform", template="b")]
    st = dag(nodes, [e("start", "a"), e("a", "b")])
    run_through(st, {"a": "fail"})
    assert st.status["a"] == "failed" and st.status["b"] == "pending"

    nodes[1] = n("a", "transform", template="a", continue_on_error=True)
    st = dag(nodes, [e("start", "a"), e("a", "b")])
    run_through(st, {"a": "fail"})
    assert st.status["b"] == "succeeded"


def test_approval_edges():
    nodes = [
        START,
        n("ok", "approval"),
        n("plain", "transform", template="p"),
        n("yes", "transform", template="y"),
        n("no", "transform", template="n"),
    ]
    edges = [e("start", "ok"), e("ok", "plain"), e("ok", "yes", "approved"), e("ok", "no", "rejected")]
    st = dag(nodes, edges)
    run_through(st, {"ok": "approved"})
    assert (st.status["plain"], st.status["yes"], st.status["no"]) == ("succeeded", "succeeded", "skipped")
    st = dag(nodes, edges)
    run_through(st, {"ok": "rejected"})
    assert (st.status["plain"], st.status["yes"], st.status["no"]) == ("skipped", "skipped", "succeeded")


def test_failed_approval_never_takes_the_approved_path():
    """An approval that fails or times out (on_timeout='fail') must not run what follows it, even if someone
    sets continue_on_error in the stored JSON (validation refuses it; the engine ignores it too)."""
    nodes = [
        START,
        n("ok", "approval"),
        n("yes", "transform", template="y"),
        n("no", "transform", template="n"),
    ]
    edges = [e("start", "ok"), e("ok", "yes"), e("ok", "no", "rejected")]
    g, problems = check(nodes, edges)
    assert not problems
    g.node("ok").continue_on_error = True  # bypass validation, as a forged version row would
    st = DagState(g, "start")
    st.advance()
    st.start("ok")
    assert st.fail("ok") is False
    st.advance()
    assert st.status["yes"] == "skipped" and st.status["no"] == "skipped"
    # A succeeded branching node without a recorded branch takes nothing either.
    st = DagState(g, "start")
    st.advance()
    st.start("ok")
    st.succeed("ok", None)
    st.advance()
    assert st.status["yes"] == "skipped"


def test_other_triggers_are_skipped():
    st = dag(
        [START, n("hook", "trigger.webhook"), n("a", "transform", template="a")],
        [e("start", "a"), e("hook", "a")],
    )
    assert st.status["hook"] == "skipped"
    assert run_through(st, {}) == [["start"], ["a"]]


# ---------------------------------------------------------------------------- built-in templates


@pytest.mark.parametrize("tpl", TEMPLATES, ids=lambda t: t["id"])
def test_templates_validate(tpl):
    _, problems = graph.validate(tpl["graph"])
    assert problems == [], messages(problems)


def test_template_helpers():
    ids = {s["id"] for s in summaries()}
    assert {"daily_research_digest", "summarize_new_documents", "webhook_agent_email"} <= ids
    g1 = template_graph("daily_research_digest")
    g1["nodes"].clear()
    assert template_graph("daily_research_digest")["nodes"], "templates must be copied, not shared"
    assert template_graph("nope") is None
