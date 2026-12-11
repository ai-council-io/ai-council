"""Idempotency key for conversation_messages: unique (conversation_id,
prompt_request_id, kind, turn_seq).

Durable persistence (rock-solid tokens, phase 2): the claude-bridge persists
chat rows with at-least-once retry, so the same row may be re-sent after a
transient failure / bridge restart. A row is identified within its turn by
``(kind, turn_seq)`` under a ``prompt_request_id``; a re-send carries identical
values, so a partial UNIQUE index (only where ``prompt_request_id`` is present)
turns a retry into a no-op at the database level — exactly-once effect
regardless of application logic. Pre-existing duplicates (should be none in
normal operation) are collapsed to the earliest row first so the index can be
created.

Revision ID: 031
Revises: 030
Create Date: 2026-06-29
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "031"
down_revision: str | None = "030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "uq_conversation_messages_idempotency"


def upgrade() -> None:
    # Collapse any pre-existing duplicates, keeping the earliest-inserted row
    # (lowest id) per identity, so the unique index can be created. A no-op on
    # a clean table.
    op.execute(
        """
        DELETE FROM conversation_messages cm
        USING conversation_messages keep
        WHERE cm.prompt_request_id IS NOT NULL
          AND keep.prompt_request_id IS NOT NULL
          AND cm.conversation_id = keep.conversation_id
          AND cm.prompt_request_id = keep.prompt_request_id
          AND cm.kind = keep.kind
          AND cm.turn_seq = keep.turn_seq
          AND cm.id > keep.id
        """,
    )
    op.create_index(
        _INDEX,
        "conversation_messages",
        ["conversation_id", "prompt_request_id", "kind", "turn_seq"],
        unique=True,
        postgresql_where="prompt_request_id IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="conversation_messages")
