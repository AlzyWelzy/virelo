# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure DAG scheduling, used by the Temporal workflow (so it must stay deterministic: no I/O, no clocks).

Semantics:
- The run starts at one trigger node; the other triggers are skipped.
- An edge is *taken* when its source succeeded and, for branching nodes, the edge's branch is the one the
  node chose (an approval's unlabelled edges count as "approved"). A failed node with continue_on_error
  takes its outgoing edges; a skipped or failed node takes none. A branching node (condition, approval)
  that failed never takes an edge, whatever its settings: a failed or timed-out approval must not lead
  down the "approved" path.
- A node becomes ready once every incoming edge is decided and at least one was taken (so parallel branches
  join, and a merge after a condition runs with whichever side ran). If all incoming edges are decided and
  none was taken, the node is skipped, which propagates downstream.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from virelo.automation.graph import NODE_TYPES, TRIGGERS, Graph

DONE = ("succeeded", "failed", "skipped", "cancelled")


@dataclass
class DagState:
    graph: Graph
    trigger_id: str
    status: dict[str, str] = field(default_factory=dict)
    branch: dict[str, str] = field(default_factory=dict)
    continued: set[str] = field(default_factory=set)  # failed but continue_on_error

    def __post_init__(self) -> None:
        for n in self.graph.nodes:
            self.status.setdefault(n.id, "pending")
        for n in self.graph.nodes:
            if n.type in TRIGGERS and n.id != self.trigger_id:
                self.status[n.id] = "skipped"

    # ------------------------------------------------------------------ transitions

    def start(self, node_id: str) -> None:
        self.status[node_id] = "running"

    def succeed(self, node_id: str, branch: str | None = None) -> None:
        self.status[node_id] = "succeeded"
        if branch is not None:
            self.branch[node_id] = branch

    def fail(self, node_id: str) -> bool:
        """Mark failed. Returns True if the run continues (the node has continue_on_error)."""
        self.status[node_id] = "failed"
        node = self.graph.node(node_id)
        if node.continue_on_error and not NODE_TYPES[node.type].branches:
            self.continued.add(node_id)
            return True
        return False

    # ------------------------------------------------------------------ queries

    def edge_taken(self, source: str, branch: str | None) -> bool | None:
        st = self.status[source]
        if st not in DONE:
            return None
        spec = NODE_TYPES[self.graph.node(source).type]
        if st == "failed":
            return source in self.continued and not spec.branches
        if st != "succeeded":
            return False
        if not spec.branches:
            return True
        chosen = self.branch.get(source)
        if chosen is None:
            return False
        if self.graph.node(source).type == "approval" and branch is None:
            return chosen == "approved"
        return branch == chosen

    def advance(self) -> list[str]:
        """Skip what can no longer run and return the pending nodes that are ready, in a stable order."""
        ready: list[str] = []
        changed = True
        while changed:
            changed = False
            ready = []
            for n in self.graph.nodes:
                if self.status[n.id] != "pending":
                    continue
                if n.id == self.trigger_id:
                    ready.append(n.id)
                    continue
                decisions = [self.edge_taken(e.source, e.branch) for e in self.graph.incoming(n.id)]
                if any(d is None for d in decisions):
                    continue
                if any(decisions):
                    ready.append(n.id)
                else:
                    self.status[n.id] = "skipped"
                    changed = True
        return sorted(ready)

    def running(self) -> list[str]:
        return sorted(k for k, v in self.status.items() if v == "running")

    def finished(self) -> bool:
        return all(v in DONE for v in self.status.values())

    def pending(self) -> list[str]:
        return sorted(k for k, v in self.status.items() if v == "pending")
