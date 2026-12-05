# SPDX-License-Identifier: AGPL-3.0-or-later
"""Model gateway: inference API keys with limits, model aliases, and the request log (docs/MODEL_GATEWAY.md).

- api_keys gains a kind ('api': the Virelo API, as before; 'inference': only the model gateway), an expiry,
  allowed models and protocols, request and token limits, and an optional workspace scope.
- model_aliases maps stable names (virelo-coder, virelo-autocomplete, ...) to whatever model actually serves
  them, so connected IDEs never need reconfiguring when the model behind an alias changes.
- gateway_requests records one row per gateway request: who, which alias and model, timings, token counts and
  outcome. Never prompts, completions or file contents.

Row-level security: aliases are installation-wide (everyone reads, administrators change); a user reads only
their own request rows, administrators read all; only the gateway (administrator context) writes them.

Revision ID: gateway_01
Revises: harden_content_02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "gateway_01"
down_revision = "harden_content_02"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)
JSONB = pg.JSONB
EMPTY_LIST = sa.text("'[]'::jsonb")
EMPTY_OBJ = sa.text("'{}'::jsonb")

# Seeded aliases. Every one points at a model the installation already runs; the chat model is whatever
# serves "virelo-chat" (gpt-oss-20b on GPU installations, the llama.cpp model in CPU mode). Administrators can
# repoint them; virelo-autocomplete is added when a fill-in-the-middle model is installed.
ALIASES = [
    ("virelo-general", "llm", "virelo-chat", "General assistant model", {}, 10),
    ("virelo-coder", "llm", "virelo-chat", "Coding agents and IDE chat", {"reasoning_effort": "medium"}, 20),
    (
        "virelo-coder-fast",
        "llm",
        "virelo-chat",
        "Quick coding answers (less reasoning)",
        {"reasoning_effort": "low"},
        30,
    ),
    (
        "virelo-reasoner",
        "llm",
        "virelo-chat",
        "Harder problems (more reasoning)",
        {"reasoning_effort": "high"},
        40,
    ),
    ("virelo-embedding", "embed", "bge-m3", "Text embeddings (BGE-M3, 1024 dimensions)", {}, 80),
    ("virelo-reranker", "rerank", "bge-reranker-v2-m3", "Reranking (BGE reranker v2 m3)", {}, 90),
]


def upgrade() -> None:
    op.add_column("api_keys", sa.Column("kind", sa.String(20), server_default="api", nullable=False))
    op.add_column("api_keys", sa.Column("expires_at", sa.DateTime(timezone=True)))
    op.add_column("api_keys", sa.Column("allowed_models", JSONB, server_default=EMPTY_LIST, nullable=False))
    op.add_column(
        "api_keys", sa.Column("allowed_protocols", JSONB, server_default=EMPTY_LIST, nullable=False)
    )
    op.add_column("api_keys", sa.Column("requests_per_minute", sa.Integer))
    op.add_column("api_keys", sa.Column("tokens_per_day", sa.Integer))
    op.create_check_constraint("api_keys_kind_check", "api_keys", "kind IN ('api', 'inference')")
    op.create_check_constraint(
        "api_keys_limits_check",
        "api_keys",
        "(requests_per_minute IS NULL OR requests_per_minute > 0) AND (tokens_per_day IS NULL OR tokens_per_day > 0)",
    )

    op.create_table(
        "model_aliases",
        sa.Column("alias", sa.String(64), primary_key=True),
        sa.Column("upstream", sa.String(20), nullable=False),
        sa.Column("served_model", sa.String(200), nullable=False),
        # ai_models.id for licence and size metadata; NULL: the installation's default model for the upstream.
        sa.Column("model_id", sa.String(120), sa.ForeignKey("ai_models.id", ondelete="SET NULL")),
        sa.Column("description", sa.String(300), server_default="", nullable=False),
        sa.Column("defaults", JSONB, server_default=EMPTY_OBJ, nullable=False),
        sa.Column("enabled", sa.Boolean, server_default=sa.true(), nullable=False),
        sa.Column("sort", sa.Integer, server_default="100", nullable=False),
        sa.Column("updated_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "upstream IN ('llm', 'coder', 'embed', 'rerank')", name="model_aliases_upstream_check"
        ),
        sa.CheckConstraint("alias ~ '^[a-z0-9][a-z0-9._-]{1,63}$'", name="model_aliases_alias_check"),
    )
    op.bulk_insert(
        sa.table(
            "model_aliases",
            sa.column("alias"),
            sa.column("upstream"),
            sa.column("served_model"),
            sa.column("description"),
            sa.column("defaults", JSONB),
            sa.column("sort", sa.Integer),
        ),
        [
            {"alias": a, "upstream": u, "served_model": m, "description": d, "defaults": df, "sort": so}
            for a, u, m, d, df, so in ALIASES
        ],
    )

    op.create_table(
        "gateway_requests",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key_id", UUID, sa.ForeignKey("api_keys.id", ondelete="SET NULL")),
        sa.Column("protocol", sa.String(30), nullable=False),
        sa.Column("alias", sa.String(64), server_default="", nullable=False),
        sa.Column("served_model", sa.String(200), server_default="", nullable=False),
        sa.Column("priority", sa.SmallInteger, server_default="1", nullable=False),
        sa.Column("stream", sa.Boolean, server_default=sa.false(), nullable=False),
        sa.Column("status_code", sa.SmallInteger, nullable=False),
        sa.Column("error", sa.String(500), server_default="", nullable=False),
        sa.Column("queue_ms", sa.Integer),
        sa.Column("ttft_ms", sa.Integer),
        sa.Column("duration_ms", sa.Integer),
        sa.Column("prompt_tokens", sa.Integer),
        sa.Column("completion_tokens", sa.Integer),
        sa.Column("tool_calls", sa.SmallInteger),
        sa.Column("client", sa.String(120), server_default="", nullable=False),
        sa.Column("trace_id", sa.String(64), server_default="", nullable=False),
        sa.Column("session_id", sa.String(80), server_default="", nullable=False),
    )
    op.create_index("gateway_requests_created_idx", "gateway_requests", ["created_at"])
    op.create_index("gateway_requests_user_created_idx", "gateway_requests", ["user_id", "created_at"])
    op.create_index("gateway_requests_key_idx", "gateway_requests", ["key_id"])
    op.execute(RLS_SQL)
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON model_aliases, gateway_requests TO virelo_app")


RLS_SQL = """
ALTER TABLE model_aliases ENABLE ROW LEVEL SECURITY;
CREATE POLICY model_aliases_read ON model_aliases FOR SELECT USING (true);
CREATE POLICY model_aliases_write ON model_aliases FOR ALL USING (app_is_admin()) WITH CHECK (app_is_admin());

ALTER TABLE gateway_requests ENABLE ROW LEVEL SECURITY;
CREATE POLICY gateway_requests_read ON gateway_requests FOR SELECT
  USING (app_is_admin() OR user_id = app_user_id());
CREATE POLICY gateway_requests_write ON gateway_requests FOR ALL USING (app_is_admin()) WITH CHECK (app_is_admin());
"""


def downgrade() -> None:
    op.drop_table("gateway_requests")
    op.drop_table("model_aliases")
    op.drop_constraint("api_keys_limits_check", "api_keys")
    op.drop_constraint("api_keys_kind_check", "api_keys")
    for c in (
        "tokens_per_day",
        "requests_per_minute",
        "allowed_protocols",
        "allowed_models",
        "expires_at",
        "kind",
    ):
        op.drop_column("api_keys", c)
