"""Drop vestigial ``agent_session.edited_files`` column.

Revision ID: 004
Revises: 003

Rationale
---------
The column was designed to be populated on ``RecordSessionBoundary(END)``,
but the only path that closes sessions (mcp-server heartbeat timeout)
does not know which files the client edited — that information lives
in ``client_hook_event`` rows emitted by the Claude Code hook. As a
result, the column was NULL for every session in production and the
hourly ``EvaluateSessionOutcomesWorkflow`` skipped every closed session.

The systematic fix is to make ``client_hook_event`` the single source
of truth: aggregate DISTINCT ``payload->>'file_path'`` for
``event_type = 'file_edit'`` inside the session's time window on read.
This migration removes the dead column. Downgrade restores it as
unconstrained NULLs — existing production data is not recoverable
because it was never written.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "004"
down_revision = "003"


def upgrade() -> None:
    op.drop_column("agent_session", "edited_files")


def downgrade() -> None:
    op.add_column(
        "agent_session",
        sa.Column("edited_files", sa.ARRAY(sa.Text()), nullable=True),
    )
