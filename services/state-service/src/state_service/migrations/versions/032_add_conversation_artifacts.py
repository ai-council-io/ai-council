"""Add ``conversation_artifacts`` for AI-chat agent-generated downloads.

The read-only AI Chat (analyst surface) gains the ability to write articles /
analyses / reports to a per-user scratch directory; the bridge harvests those
files and stores their bytes here so the user can download them from the chat.

The scratch directory on the bridge host is ephemeral working space — THIS
table is the durable copy the owner-authenticated download streams from. Rows
hang off a ``Conversation`` (CASCADE) so they self-clean when the chat is
deleted (the chosen lifecycle: artifacts "live within the chat", no separate
GC). ``(conversation_id, sha256)`` is UNIQUE so re-publishing byte-identical
content collapses to one blob instead of duplicating it.

Revision ID: 032
Revises: 031
Create Date: 2026-06-30
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "032"
down_revision: str | None = "031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "conversation_artifacts",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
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
        # Company tenancy (ADR-041) — denormalised from the parent conversation.
        sa.Column("company_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column(
            "message_seq",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_conversation_artifacts_conv",
        "conversation_artifacts",
        ["conversation_id"],
    )
    # Dedup re-published identical content per conversation.
    op.create_index(
        "uq_conversation_artifacts_conv_sha",
        "conversation_artifacts",
        ["conversation_id", "sha256"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        "uq_conversation_artifacts_conv_sha",
        table_name="conversation_artifacts",
    )
    op.drop_index(
        "ix_conversation_artifacts_conv",
        table_name="conversation_artifacts",
    )
    op.drop_table("conversation_artifacts")
