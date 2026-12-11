"""Link a client (hook) session to its MCP transport session.

One Claude Code session produces TWO unrelated `agent_session` rows and nothing joined them:

* `0e592346-…-dd6b-…` — client `claude-code`, written by the hooks, carrying every
  `file_read` / `file_edit` event;
* `ecee50ba30274cd9…`  — client `ai-council-mcp`, from the `mcp-session-id` header, carrying
  every MCP tool call.

Measured across the whole install on 2026-08-14: 469 hook sessions, 1020 MCP sessions, **zero**
shared ids. So no query could attribute a session's tool calls and its file activity to each
other, and the live dashboard showed each half as a separate, half-blind session.

`X-AI-Council-Session-ID` exists in the resolution order for exactly this and nobody sets it —
and nobody can, because `.mcp.json` headers are resolved when the config loads, not per session.
So the link is established by CO-OBSERVATION instead: both channels see the same discrete MCP
tool call, one recording it under each id, and a narrow time window over `(tool_name, project)`
identifies the pair.

The table stays deliberately thin — the two ids, what proved the link, and when. It is evidence,
not a second source of truth about sessions.

Revision ID: 012
Revises: 011
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "012"
down_revision = "011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "session_link",
        # The hook-side id is the primary key: a client session has at most one MCP transport
        # at a time, and re-observing the same pair must update rather than accumulate.
        sa.Column("client_session_id", sa.Text, primary_key=True),
        sa.Column("mcp_session_id", sa.Text, nullable=False),
        # What proved it, kept so a wrong link can be explained rather than just deleted.
        sa.Column("evidence_tool", sa.Text, nullable=False),
        sa.Column("linked_at", sa.DateTime(timezone=True), nullable=False),
        # No FK to `agent_session`: the two rows may not exist yet when the link is observed
        # (the boundary RPC and the hook race), and a link is still true evidence without them.
    )
    # The reverse lookup the dashboard needs: given an MCP session, find its hook session.
    op.create_index(
        "ix_session_link_mcp_session_id", "session_link", ["mcp_session_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_session_link_mcp_session_id", table_name="session_link")
    op.drop_table("session_link")
