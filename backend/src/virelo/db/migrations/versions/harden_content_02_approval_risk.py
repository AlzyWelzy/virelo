# SPDX-License-Identifier: AGPL-3.0-or-later
"""High-risk approvals are decided by workspace owners and admins only, also at the database layer.

Members could approve or deny every tool call of the answers they started and every automation approval step.
A high-risk tool call (one that can change something outside Virelo: HTTP requests, writing files, running
commands, committing) and an automation approval step that leads to a high-risk step (an HTTP request) are now
decided by workspace owners and admins (and installation administrators); members still see them, and decide
the low-risk ones as before.

Each approval records whether it is high-risk (`high_risk`, set when the request is opened), and the update
policies check it. New rows default to high-risk, the safe side for a writer that forgets to set it.

Also: a knowledge document made from a file is deleted with the file (its chunks with it), so a deleted file
stops being searchable at once, whichever path deleted it. The foreign key used to keep the document (and its
chunks) with an empty asset_id. Documents already left behind that way are removed by the nightly maintenance
(collab.maintenance.purge_knowledge_orphans), not here.

Revision ID: harden_content_02
Revises: harden_identity_01
"""

from __future__ import annotations

from alembic import op

revision = "harden_content_02"
down_revision = "harden_identity_01"
branch_labels = None
depends_on = None

# virelo.agents.registry: the tools with risk "high" when this migration was written (for existing rows only;
# new rows get the flag from the registry).
_HIGH_RISK_TOOLS = ("http_request", "write_file", "apply_patch", "run_command", "git_commit", "git_branch")

_OWN_RUN = "EXISTS (SELECT 1 FROM runs r WHERE r.id = run_id AND r.created_by = app_user_id())"
_MANAGERS = "app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin')"
_AGENT_DECIDE = f"{_MANAGERS} OR (app_ws_role(workspace_id) = 'member' AND NOT high_risk AND {_OWN_RUN})"
_AUTOMATION_DECIDE = f"{_MANAGERS} OR (app_ws_role(workspace_id) = 'member' AND NOT high_risk)"

_tools = ", ".join(f"'{t}'" for t in _HIGH_RISK_TOOLS)

UPGRADE_SQL = f"""
ALTER TABLE agent_tool_approvals ADD COLUMN high_risk boolean NOT NULL DEFAULT true;
UPDATE agent_tool_approvals SET high_risk = (tool_name IN ({_tools}));

ALTER TABLE automation_approvals ADD COLUMN high_risk boolean NOT NULL DEFAULT false;
-- Requests still waiting: high-risk when their workflow version has an HTTP request step anywhere (a cautious
-- reading; new requests check only the steps reachable from the approval step).
UPDATE automation_approvals a SET high_risk = true
  WHERE a.status = 'pending' AND EXISTS (
    SELECT 1 FROM automation_runs r
      JOIN automation_versions v ON v.automation_id = r.automation_id AND v.version = r.version
      CROSS JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(v.graph -> 'nodes') = 'array' THEN v.graph -> 'nodes' ELSE '[]'::jsonb END
      ) n
     WHERE r.id = a.run_id AND n ->> 'type' = 'http.request');
ALTER TABLE automation_approvals ALTER COLUMN high_risk SET DEFAULT true;

ALTER TABLE knowledge_documents DROP CONSTRAINT knowledge_documents_asset_id_fkey;
ALTER TABLE knowledge_documents ADD CONSTRAINT knowledge_documents_asset_id_fkey
  FOREIGN KEY (asset_id) REFERENCES assets(id) ON DELETE CASCADE;
CREATE INDEX IF NOT EXISTS knowledge_documents_asset_idx ON knowledge_documents (asset_id);

DROP POLICY agent_tool_approvals_update ON agent_tool_approvals;
CREATE POLICY agent_tool_approvals_update ON agent_tool_approvals FOR UPDATE
  USING ({_AGENT_DECIDE}) WITH CHECK ({_AGENT_DECIDE});
DROP POLICY automation_approvals_update ON automation_approvals;
CREATE POLICY automation_approvals_update ON automation_approvals FOR UPDATE
  USING ({_AUTOMATION_DECIDE}) WITH CHECK ({_AUTOMATION_DECIDE});
"""

_OLD_AGENT_DECIDE = f"{_MANAGERS} OR (app_ws_role(workspace_id) = 'member' AND {_OWN_RUN})"
_OLD_AUTOMATION_DECIDE = "app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member')"

DOWNGRADE_SQL = f"""
DROP INDEX IF EXISTS knowledge_documents_asset_idx;
ALTER TABLE knowledge_documents DROP CONSTRAINT knowledge_documents_asset_id_fkey;
ALTER TABLE knowledge_documents ADD CONSTRAINT knowledge_documents_asset_id_fkey
  FOREIGN KEY (asset_id) REFERENCES assets(id) ON DELETE SET NULL;
DROP POLICY agent_tool_approvals_update ON agent_tool_approvals;
CREATE POLICY agent_tool_approvals_update ON agent_tool_approvals FOR UPDATE
  USING ({_OLD_AGENT_DECIDE}) WITH CHECK ({_OLD_AGENT_DECIDE});
DROP POLICY automation_approvals_update ON automation_approvals;
CREATE POLICY automation_approvals_update ON automation_approvals FOR UPDATE
  USING ({_OLD_AUTOMATION_DECIDE}) WITH CHECK ({_OLD_AUTOMATION_DECIDE});
ALTER TABLE automation_approvals DROP COLUMN high_risk;
ALTER TABLE agent_tool_approvals DROP COLUMN high_risk;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
