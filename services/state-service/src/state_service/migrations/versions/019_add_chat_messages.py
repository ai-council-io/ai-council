"""Add ``chat_messages`` table for workspace chat history.

Workspace chat events (user prompt, aggregated assistant text segments,
tool start/result, permission/question events with resolutions, per-turn
``turn_complete``, stream-side error/warning) are persisted here so the
chat panel can be hydrated after a page refresh and so the full history
is available for offline analysis later.

Scope is enforced by the denormalised ``user_id`` column — list queries
filter by ``(task_id, user_id)`` to give defence in depth on top of the
gateway's task-ownership check.

Why server-assigned ``seq`` (not just ``id`` ordering):
- ``id`` is autoincrement at the BIGSERIAL level and could in theory
  shift if two writers race. ``seq`` is computed inside the append
  transaction (``SELECT MAX(seq) FOR UPDATE`` on the parent task row)
  and gives a per-task monotonic order independent of insert id.

Why ``turn_seq``:
- The UI hydrates from this table and then opens a WebSocket. Live
  events arriving on the WebSocket lack ``id`` / ``seq`` (those are
  assigned server-side after persistence). Dedupe between hydrated
  rows and live events is by ``(prompt_request_id, kind, turn_seq)``.

Revision ID: 019
Revises: 018
Create Date: 2026-05-03
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "019"
down_revision: str | None = "018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chat_messages",
        sa.Column(
            "id",
            sa.BigInteger(),
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column(
            "task_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("session_id", sa.String(length=128), nullable=True),
        sa.Column("prompt_request_id", sa.String(length=64), nullable=True),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("attachments", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column(
            "turn_seq",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    # Drives ordered list per task and enforces seq uniqueness.
    op.create_index(
        "ix_chat_messages_task_seq",
        "chat_messages",
        ["task_id", "seq"],
        unique=True,
    )
    # Per-turn lookup (UI dedupe of live events vs hydrated rows).
    op.create_index(
        "ix_chat_messages_task_turn",
        "chat_messages",
        ["task_id", "prompt_request_id", "turn_seq"],
    )
    # For future cross-task per-user analytics.
    op.create_index(
        "ix_chat_messages_user_id",
        "chat_messages",
        ["user_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_chat_messages_user_id", table_name="chat_messages")
    op.drop_index("ix_chat_messages_task_turn", table_name="chat_messages")
    op.drop_index("ix_chat_messages_task_seq", table_name="chat_messages")
    op.drop_table("chat_messages")
