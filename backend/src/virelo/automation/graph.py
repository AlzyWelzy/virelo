# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workflow graphs: the node catalogue, per-node configuration models and validation.

A graph is JSON: `{"nodes": [...], "edges": [...]}`. Each node has an identifier that templates use
(`{{ nodes.<id>.output... }}`), a type from NODE_TYPES and a type-specific `config`. Edges connect an output of
one node to another; edges leaving a `condition` carry a branch ("true"/"false"), edges leaving an
`approval` may carry "approved"/"rejected". The graph must be acyclic: repetition is expressed with a node's
`for_each`, which is bounded (limits.max_loop_items).
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from virelo.automation import cron, expr, templating
from virelo.automation.limits import limits

NODE_ID = re.compile(r"^[a-z][a-z0-9_]{0,39}\Z")
SECRET_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}\Z")
DENIED_JOB_PREFIXES = ("models.",)  # installation-wide administration, not workspace work


class _Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------- node configs


class ManualTrigger(_Cfg):
    sample_input: dict[str, Any] = Field(default_factory=dict, description="Default input for test runs")


class ScheduleTrigger(_Cfg):
    cron: str = Field("0 7 * * *", max_length=120, description="Five-field cron expression")
    timezone: str = Field("UTC", max_length=64, description="IANA time zone, e.g. Europe/Berlin")


class WebhookTrigger(_Cfg):
    pass


class AgentRun(_Cfg):
    agent: str = Field("assistant", description="'assistant' (the chat agent) or a specialist name")
    prompt: str = Field(min_length=1, max_length=20_000)


class WebSearch(_Cfg):
    query: str = Field(min_length=1, max_length=2000)
    max_results: int = Field(8, ge=1, le=20)
    time_range: Literal["day", "week", "month", "year"] | None = None


class FetchUrl(_Cfg):
    url: str = Field(min_length=1, max_length=4000)


class KnowledgeSearch(_Cfg):
    mode: Literal["search", "recent"] = "search"
    query: str = Field("", max_length=4000)
    collection: str = Field("", max_length=200, description="Collection name; empty = all")
    k: int = Field(6, ge=1, le=20)
    since_hours: int = Field(24, ge=1, le=24 * 30, description="'recent' mode: documents added this recently")


class JobSubmit(_Cfg):
    kind: str = Field(min_length=1, max_length=60)
    input: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(3, ge=3, le=5)


class Condition(_Cfg):
    expression: str = Field(min_length=1, max_length=2000)


class Transform(_Cfg):
    template: str = Field(min_length=1, max_length=20_000)
    output: Literal["text", "json"] = "text"


class HttpRequest(_Cfg):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"] = "GET"
    url: str = Field(min_length=1, max_length=4000)
    headers: dict[str, str] = Field(default_factory=dict)
    body: str = Field("", max_length=100_000)
    body_type: Literal["json", "text"] = "json"
    fail_on_status: bool = True

    @field_validator("headers")
    @classmethod
    def _headers(cls, v: dict[str, str]) -> dict[str, str]:
        if len(v) > 20:
            raise ValueError("at most 20 headers")
        for k in v:
            if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", k):
                raise ValueError(f"invalid header name {k!r}")
            if k.lower() in FORBIDDEN_HEADERS:
                raise ValueError(f"header {k!r} cannot be set")
        return v


FORBIDDEN_HEADERS = {
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "upgrade",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "keep-alive",
    "cookie",
}


class EmailSend(_Cfg):
    to: list[str] = Field(default_factory=lambda: ["me"], min_length=1, max_length=10)
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=50_000)


class Notify(_Cfg):
    to: list[str] = Field(default_factory=lambda: ["me"], min_length=1, max_length=10)
    title: str = Field(min_length=1, max_length=300)
    message: str = Field("", max_length=20_000)


class Approval(_Cfg):
    title: str = Field("Approval needed", min_length=1, max_length=300)
    message: str = Field("", max_length=20_000)
    timeout_hours: float = Field(24, gt=0, le=24 * 7)
    on_timeout: Literal["reject", "fail"] = "reject"
    notify: bool = Field(True, description="Email workspace writers when approval is requested")


class Delay(_Cfg):
    amount: float = Field(gt=0)
    unit: Literal["seconds", "minutes", "hours", "days"] = "minutes"

    def seconds(self) -> float:
        return self.amount * {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}[self.unit]


# ---------------------------------------------------------------------------- catalogue


class NodeType(BaseModel):
    type: str
    label: str
    category: Literal["trigger", "ai", "data", "logic", "action", "flow"]
    about: str
    config: type[_Cfg]
    # Which fields are templates (rendered with the run's data) and which is an expression.
    template_fields: tuple[str, ...] = ()
    expression_fields: tuple[str, ...] = ()
    branches: tuple[str, ...] = ()
    default_timeout_s: int = 120
    default_retries: int = 0
    for_each: bool = True
    # Executed inside the workflow (waiting) rather than as a single activity.
    in_workflow: bool = False
    # "high": can change something outside Virelo (like the agents' high-risk tools). An approval step that
    # leads to a high-risk step is a high-risk approval: only workspace owners and admins decide it.
    risk: Literal["low", "high"] = "low"

    model_config = ConfigDict(arbitrary_types_allowed=True)


NODE_TYPES: dict[str, NodeType] = {
    t.type: t
    for t in [
        NodeType(
            type="trigger.manual",
            label="Manual trigger",
            category="trigger",
            about="Start the workflow by hand (Run button or API), with optional JSON input.",
            config=ManualTrigger,
            for_each=False,
        ),
        NodeType(
            type="trigger.schedule",
            label="Schedule",
            category="trigger",
            about="Start on a cron schedule while the workflow is enabled.",
            config=ScheduleTrigger,
            for_each=False,
        ),
        NodeType(
            type="trigger.webhook",
            label="Webhook",
            category="trigger",
            about="Start when a POST arrives at the workflow's secret URL while it is enabled.",
            config=WebhookTrigger,
            for_each=False,
        ),
        NodeType(
            type="agent.run",
            label="Agent",
            category="ai",
            about="Run the assistant or a specialist on a prompt built from earlier results.",
            config=AgentRun,
            template_fields=("prompt",),
            default_timeout_s=1800,
            in_workflow=True,
        ),
        NodeType(
            type="tool.web_search",
            label="Web search",
            category="data",
            about="Search the web through the bundled SearXNG.",
            config=WebSearch,
            template_fields=("query",),
            default_timeout_s=60,
            default_retries=2,
        ),
        NodeType(
            type="tool.fetch_url",
            label="Fetch URL",
            category="data",
            about="Read a public web page as text (internal addresses are refused).",
            config=FetchUrl,
            template_fields=("url",),
            default_timeout_s=60,
            default_retries=2,
        ),
        NodeType(
            type="knowledge.search",
            label="Knowledge",
            category="data",
            about="Search the workspace knowledge base, or list recently added documents.",
            config=KnowledgeSearch,
            template_fields=("query", "collection"),
            default_timeout_s=60,
            default_retries=2,
        ),
        NodeType(
            type="job.submit",
            label="Background job",
            category="action",
            about="Start a background job (any job kind) and wait for it to finish.",
            config=JobSubmit,
            template_fields=("input",),
            default_timeout_s=3600,
            in_workflow=True,
        ),
        NodeType(
            type="condition",
            label="Condition",
            category="logic",
            about="Branch on an expression: follows the 'true' or the 'false' edges.",
            config=Condition,
            expression_fields=("expression",),
            branches=("true", "false"),
            default_timeout_s=30,
            for_each=False,
        ),
        NodeType(
            type="transform",
            label="Transform",
            category="logic",
            about="Build text or JSON from earlier results with a template.",
            config=Transform,
            template_fields=("template",),
            default_timeout_s=30,
        ),
        NodeType(
            type="http.request",
            label="HTTP request",
            category="action",
            about="Call a public HTTP API (internal addresses are refused).",
            config=HttpRequest,
            template_fields=("url", "headers", "body"),
            default_timeout_s=60,
            risk="high",
        ),
        NodeType(
            type="email.send",
            label="Send email",
            category="action",
            about="Email workspace members ('me' is the person the run acts for).",
            config=EmailSend,
            template_fields=("to", "subject", "body"),
            default_timeout_s=60,
        ),
        NodeType(
            type="notify",
            label="Notify",
            category="action",
            about="Notify workspace members (by email until in-app notifications exist).",
            config=Notify,
            template_fields=("to", "title", "message"),
            default_timeout_s=60,
        ),
        NodeType(
            type="approval",
            label="Approval",
            category="flow",
            about="Pause until a workspace member approves or rejects, with a timeout.",
            config=Approval,
            template_fields=("title", "message"),
            branches=("approved", "rejected"),
            for_each=False,
            in_workflow=True,
        ),
        NodeType(
            type="delay",
            label="Delay",
            category="flow",
            about="Wait for a while before continuing.",
            config=Delay,
            for_each=False,
            in_workflow=True,
        ),
    ]
}
TRIGGERS = {k for k, v in NODE_TYPES.items() if v.category == "trigger"}


# ---------------------------------------------------------------------------- graph models


class Position(BaseModel):
    x: float = 0
    y: float = 0


class NodeIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=40)
    type: str
    label: str = Field("", max_length=120)
    config: dict[str, Any] = Field(default_factory=dict)
    position: Position = Field(default_factory=Position)
    retries: int | None = Field(None, ge=0, le=10)
    timeout_s: int | None = Field(None, ge=1)
    continue_on_error: bool = False
    for_each: str = Field("", max_length=2000)


class EdgeIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=100)
    source: str
    target: str
    branch: str | None = None


class Graph(BaseModel):
    model_config = ConfigDict(extra="ignore")

    nodes: list[NodeIn] = Field(default_factory=list)
    edges: list[EdgeIn] = Field(default_factory=list)

    def node(self, node_id: str) -> NodeIn:
        for n in self.nodes:
            if n.id == node_id:
                return n
        raise KeyError(node_id)

    def by_id(self) -> dict[str, NodeIn]:
        return {n.id: n for n in self.nodes}

    def incoming(self, node_id: str) -> list[EdgeIn]:
        return [e for e in self.edges if e.target == node_id]

    def outgoing(self, node_id: str) -> list[EdgeIn]:
        return [e for e in self.edges if e.source == node_id]


class Problem(BaseModel):
    node_id: str | None = None
    edge_id: str | None = None
    field: str | None = None
    message: str


def node_config(node: NodeIn) -> _Cfg:
    return NODE_TYPES[node.type].config.model_validate(node.config)


def timeout_s(node: NodeIn, cap: int | None = None) -> int:
    t = node.timeout_s or NODE_TYPES[node.type].default_timeout_s
    return max(1, min(t, limits().max_node_timeout_s if cap is None else cap))


def retries(node: NodeIn, cap: int | None = None) -> int:
    r = NODE_TYPES[node.type].default_retries if node.retries is None else node.retries
    return max(0, min(r, limits().max_retries if cap is None else cap))


def _template_problems(node: NodeIn, cfg: _Cfg, spec: NodeType) -> list[Problem]:
    out: list[Problem] = []

    def walk(v: Any, field: str) -> None:
        if isinstance(v, str):
            if err := templating.check(v):
                out.append(Problem(node_id=node.id, field=field, message=err))
            elif node.type != "http.request" and templating.uses_secrets(v):
                out.append(
                    Problem(
                        node_id=node.id,
                        field=field,
                        message="Secrets can only be used in HTTP request steps.",
                    )
                )
        elif isinstance(v, dict):
            for x in v.values():
                walk(x, field)
        elif isinstance(v, list):
            for x in v:
                walk(x, field)

    for f in spec.template_fields:
        walk(getattr(cfg, f), f)
    for f in spec.expression_fields:
        if err := expr.check(getattr(cfg, f)):
            out.append(Problem(node_id=node.id, field=f, message=err))
    return out


def job_kind_refusal(kind: str) -> str:
    from virelo.jobs.base import KINDS

    if kind in KINDS:
        return (
            f"Job kind {kind!r} can't be started from an automation: it is started from its own page. "
            "Remove or change this step."
        )
    return f"Unknown job kind {kind!r}."


def _config_problems(node: NodeIn, cfg: _Cfg, specialists: set[str], job_kinds: set[str]) -> list[Problem]:
    lim = limits()
    p: list[Problem] = []
    if isinstance(cfg, ScheduleTrigger):
        if err := cron.validate(cfg.cron, cfg.timezone, lim.min_schedule_interval_minutes):
            p.append(Problem(node_id=node.id, field="cron", message=err))
    elif isinstance(cfg, AgentRun):
        if cfg.agent != "assistant" and cfg.agent not in specialists:
            p.append(
                Problem(
                    node_id=node.id,
                    field="agent",
                    message=f"Unknown agent {cfg.agent!r}. Use 'assistant' or one of: {', '.join(sorted(specialists))}.",
                )
            )
    elif isinstance(cfg, KnowledgeSearch):
        if cfg.mode == "search" and not cfg.query.strip():
            p.append(Problem(node_id=node.id, field="query", message="A search query is required."))
    elif isinstance(cfg, JobSubmit):
        if cfg.kind.startswith(DENIED_JOB_PREFIXES):
            p.append(
                Problem(
                    node_id=node.id, field="kind", message=f"Job kind {cfg.kind!r} is for administrators."
                )
            )
        elif cfg.kind not in job_kinds:
            p.append(Problem(node_id=node.id, field="kind", message=job_kind_refusal(cfg.kind)))
    elif isinstance(cfg, Delay):
        if cfg.seconds() > lim.max_delay_seconds:
            p.append(Problem(node_id=node.id, field="amount", message="Delay is longer than allowed."))
    elif isinstance(cfg, Approval) and cfg.timeout_hours * 3600 > lim.max_approval_seconds:
        p.append(Problem(node_id=node.id, field="timeout_hours", message="Timeout is longer than allowed."))
    return p


def validate(
    raw: dict[str, Any], *, specialists: set[str] | None = None, job_kinds: set[str] | None = None
) -> tuple[Graph | None, list[Problem]]:
    """Parse and check a graph. Returns (graph, problems); the graph is None if it could not be parsed."""
    lim = limits()
    if specialists is None:
        from virelo.agents.specialists import BY_NAME

        specialists = set(BY_NAME)
    if job_kinds is None:
        # The same allowlist as POST /workspaces/{id}/jobs (direct kinds only).
        from virelo.jobs.base import submittable_kinds

        job_kinds = {k.name for k in submittable_kinds()}
    try:
        g = Graph.model_validate(raw)
    except ValidationError as e:
        return None, [Problem(message=f"{'.'.join(map(str, x['loc']))}: {x['msg']}") for x in e.errors()[:20]]

    problems: list[Problem] = []
    if len(g.nodes) > lim.max_nodes:
        problems.append(Problem(message=f"A workflow can have at most {lim.max_nodes} nodes."))
    if len(g.edges) > lim.max_edges:
        problems.append(Problem(message=f"A workflow can have at most {lim.max_edges} connections."))
    if problems:
        return g, problems

    ids: set[str] = set()
    for n in g.nodes:
        if not NODE_ID.match(n.id):
            problems.append(
                Problem(
                    node_id=n.id,
                    field="id",
                    message="Node ids start with a lowercase letter and use only a-z, 0-9 and _ (max 40).",
                )
            )
        if n.id in ids:
            problems.append(Problem(node_id=n.id, field="id", message=f"Duplicate node id {n.id!r}."))
        ids.add(n.id)
        spec = NODE_TYPES.get(n.type)
        if spec is None:
            problems.append(Problem(node_id=n.id, field="type", message=f"Unknown node type {n.type!r}."))
            continue
        try:
            cfg = node_config(n)
        except ValidationError as e:
            for x in e.errors()[:5]:
                problems.append(
                    Problem(node_id=n.id, field=".".join(map(str, x["loc"])) or None, message=x["msg"])
                )
            continue
        problems += _config_problems(n, cfg, specialists, job_kinds)
        problems += _template_problems(n, cfg, spec)
        if n.continue_on_error and spec.branches:
            problems.append(
                Problem(
                    node_id=n.id,
                    field="continue_on_error",
                    message=f"{spec.label} steps choose a branch, so they cannot continue after failing.",
                )
            )
        if n.for_each.strip():
            if not spec.for_each:
                problems.append(
                    Problem(node_id=n.id, field="for_each", message=f"{spec.label} nodes cannot loop.")
                )
            elif err := expr.check(n.for_each):
                problems.append(Problem(node_id=n.id, field="for_each", message=err))
        if n.timeout_s and n.timeout_s > lim.max_node_timeout_s:
            problems.append(
                Problem(
                    node_id=n.id,
                    field="timeout_s",
                    message=f"Timeout is capped at {lim.max_node_timeout_s} s.",
                )
            )
        if n.retries and n.retries > lim.max_retries:
            problems.append(
                Problem(node_id=n.id, field="retries", message=f"At most {lim.max_retries} retries.")
            )

    by_id = g.by_id()
    seen_edges: set[tuple[str, str, str | None]] = set()
    edge_ids: set[str] = set()
    for e in g.edges:
        if e.id in edge_ids:
            problems.append(Problem(edge_id=e.id, message="Duplicate connection id."))
        edge_ids.add(e.id)
        src, dst = by_id.get(e.source), by_id.get(e.target)
        if src is None or dst is None:
            problems.append(Problem(edge_id=e.id, message="Connection points at a node that does not exist."))
            continue
        if e.source == e.target:
            problems.append(
                Problem(edge_id=e.id, node_id=e.source, message="A node cannot connect to itself.")
            )
        if dst.type in TRIGGERS:
            problems.append(
                Problem(edge_id=e.id, node_id=dst.id, message="Triggers cannot have incoming connections.")
            )
        spec = NODE_TYPES.get(src.type)
        if spec is not None:
            if src.type == "condition" and e.branch not in spec.branches:
                problems.append(
                    Problem(
                        edge_id=e.id,
                        node_id=src.id,
                        message="Connections from a condition must be 'true' or 'false'.",
                    )
                )
            elif src.type == "approval" and e.branch not in (None, *spec.branches):
                problems.append(Problem(edge_id=e.id, node_id=src.id, message="Invalid approval branch."))
            elif not spec.branches and e.branch is not None:
                problems.append(
                    Problem(edge_id=e.id, node_id=src.id, message=f"{spec.label} has no branches.")
                )
        key = (e.source, e.target, e.branch)
        if key in seen_edges:
            problems.append(Problem(edge_id=e.id, message="Duplicate connection."))
        seen_edges.add(key)

    triggers = [n for n in g.nodes if n.type in TRIGGERS]
    if not triggers:
        problems.append(Problem(message="Add a trigger: manual, schedule or webhook."))
    for t in ("trigger.schedule", "trigger.webhook"):
        if sum(1 for n in g.nodes if n.type == t) > 1:
            problems.append(Problem(message=f"Use at most one {NODE_TYPES[t].label.lower()} trigger."))

    if not problems:
        if cyc := find_cycle(g):
            problems.append(
                Problem(node_id=cyc, message="The workflow has a loop. Use 'for each' to repeat a step.")
            )
        else:
            reach = reachable(g, [t.id for t in triggers])
            for n in g.nodes:
                if n.id not in reach:
                    problems.append(
                        Problem(node_id=n.id, message="Not connected to a trigger, so it would never run.")
                    )
    return g, problems


def find_cycle(g: Graph) -> str | None:
    """Kahn's algorithm; returns a node on a cycle, or None if the graph is acyclic."""
    indeg = {n.id: 0 for n in g.nodes}
    for e in g.edges:
        if e.target in indeg:
            indeg[e.target] += 1
    queue = sorted(k for k, v in indeg.items() if v == 0)
    seen = 0
    while queue:
        cur = queue.pop()
        seen += 1
        for e in g.outgoing(cur):
            indeg[e.target] -= 1
            if indeg[e.target] == 0:
                queue.append(e.target)
    if seen == len(indeg):
        return None
    return min(k for k, v in indeg.items() if v > 0)


def reachable(g: Graph, starts: list[str]) -> set[str]:
    seen = set(starts)
    stack = list(starts)
    while stack:
        cur = stack.pop()
        for e in g.outgoing(cur):
            if e.target not in seen:
                seen.add(e.target)
                stack.append(e.target)
    return seen


def approval_is_high_risk(g: Graph, approval_node_id: str) -> bool:
    """Whether a decision on this approval step can let a high-risk step run: any step reachable from it,
    on either branch (a rejection can lead somewhere too), is high-risk."""
    nodes = g.by_id()
    out: dict[str, list[str]] = {}
    for e in g.edges:
        out.setdefault(e.source, []).append(e.target)
    seen: set[str] = set()
    todo = list(out.get(approval_node_id, []))
    while todo:
        nid = todo.pop()
        if nid in seen:
            continue
        seen.add(nid)
        n = nodes.get(nid)
        if n is not None and n.type in NODE_TYPES and NODE_TYPES[n.type].risk == "high":
            return True
        todo += out.get(nid, [])
    return False


def catalogue() -> list[dict[str, Any]]:
    """Node types for the editor palette, with a JSON schema of each config."""
    return [
        {
            "type": t.type,
            "label": t.label,
            "category": t.category,
            "about": t.about,
            "schema": t.config.model_json_schema(),
            "defaults": _defaults(t.config),
            "template_fields": list(t.template_fields),
            "expression_fields": list(t.expression_fields),
            "branches": list(t.branches),
            "default_timeout_s": t.default_timeout_s,
            "default_retries": t.default_retries,
            "for_each": t.for_each,
            "risk": t.risk,
        }
        for t in NODE_TYPES.values()
    ]


def _defaults(cfg: type[_Cfg]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, f in cfg.model_fields.items():
        if f.default_factory is not None:
            out[name] = f.default_factory()  # type: ignore[call-arg]
        elif not f.is_required():
            out[name] = f.default
    return out


def schedule_nodes(g: Graph) -> list[tuple[NodeIn, ScheduleTrigger]]:
    """Schedule triggers with a valid configuration. An invalid one is reported by validate() as a problem;
    raising here made every automation listing of the workspace fail with a 500."""
    out = []
    for n in g.nodes:
        if n.type == "trigger.schedule":
            try:
                out.append((n, ScheduleTrigger.model_validate(n.config)))
            except ValidationError:
                continue
    return out


def has_webhook(g: Graph) -> bool:
    return any(n.type == "trigger.webhook" for n in g.nodes)


def pick_trigger(g: Graph, trigger: str) -> NodeIn | None:
    """The trigger node a run starts from: the node of that trigger type, else (manual/test) the first one."""
    want = {"schedule": "trigger.schedule", "webhook": "trigger.webhook"}.get(trigger, "trigger.manual")
    for n in g.nodes:
        if n.type == want:
            return n
    if trigger in ("manual", "test", "rerun"):
        return next((n for n in g.nodes if n.type in TRIGGERS), None)
    return None
