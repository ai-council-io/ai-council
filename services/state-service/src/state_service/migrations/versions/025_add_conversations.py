"""Add ``conversations`` + ``conversation_messages`` for persistent AI Chat.

The standalone AI Chat (UI ``/projects/:id/chat``) gains DB-backed history,
per-user conversation lists, and share/fork between users. Unlike workspace
``chat_messages`` (parented to a ``Task``), these hang off a free-standing
``conversations`` row so they can be listed per user, resumed, and copied.

``conversations``:
- ``is_snapshot`` marks a frozen read-only copy minted for link-sharing;
  ``public_token`` (UNIQUE, NULL on non-snapshots) backs the unauthenticated
  read-only view.
- ``forked_from_conversation_id`` (SET NULL) + ``forked_from_user_id`` record
  provenance for every copy (email-share, link-snapshot, link-import).

``conversation_messages`` mirrors ``chat_messages``: server-assigned per-
conversation ``seq`` (``SELECT MAX(seq) FOR UPDATE`` on the parent row),
``turn_seq`` ordering within a ``prompt_request_id``, denormalised
``user_id`` / ``project_id`` for ownership-scoped list queries.

Revision ID: 025
Revises: 024
Create Date: 2026-05-31
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "025"
down_revision: str | None = "024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=False),
            primary_key=True,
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
        sa.Column(
            "title",
            sa.String(length=200),
            nullable=False,
            server_default=sa.text("'New chat'"),
        ),
        sa.Column(
            "is_snapshot",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("public_token", sa.String(length=64), nullable=True),
        sa.Column(
            "forked_from_conversation_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("conversations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("forked_from_user_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    # Per-user, per-project history list (newest-updated first).
    op.create_index(
        "ix_conversations_user_project_updated",
        "conversations",
        ["user_id", "project_id", "updated_at"],
    )
    # Public-token read path; UNIQUE (NULLs distinct → no collision on
    # non-snapshot rows).
    op.create_index(
        "ix_conversations_public_token",
        "conversations",
        ["public_token"],
        unique=True,
    )

    op.create_table(
        "conversation_messages",
        sa.Column(
            "id",
            sa.BigInteger(),
            primary_key=True,
            autoincrement=True,
        ),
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
    # Ordered list per conversation + seq uniqueness.
    op.create_index(
        "ix_conversation_messages_conv_seq",
        "conversation_messages",
        ["conversation_id", "seq"],
        unique=True,
    )
    op.create_index(
        "ix_conversation_messages_conv",
        "conversation_messages",
        ["conversation_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_conversation_messages_conv", table_name="conversation_messages",
    )
    op.drop_index(
        "ix_conversation_messages_conv_seq", table_name="conversation_messages",
    )
    op.drop_table("conversation_messages")
    op.drop_index("ix_conversations_public_token", table_name="conversations")
    op.drop_index(
        "ix_conversations_user_project_updated", table_name="conversations",
    )
    op.drop_table("conversations")
