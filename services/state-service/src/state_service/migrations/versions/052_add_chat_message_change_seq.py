"""A change cursor for the workspace transcript, because ``seq`` is not one.

## Why a second counter

``chat_messages.seq`` orders a task's transcript, and for a table that only ever grew it would
also be a fine polling cursor: ask for everything after the highest seq you hold, get what is
new. The table does not only grow. ``append_chat_message`` REWRITES a turn's terminal row when a
better-informed producer supersedes it — a completion outranking an earlier failure, an
orchestrator's verdict replacing a transport guess. The rewrite changes ``kind``, ``content`` and
``payload``, and when the turn is still the newest one it moves the row to a fresh ``seq`` so the
turn's ending stays at the turn's end.

Both halves defeat a seq cursor. An in-place edit of an old row happens entirely BELOW the
cursor, so a poller never learns the turn's verdict changed. A moved row arrives above the cursor
carrying an ``id`` the poller already holds at a lower seq, so a naive append shows the same row
twice.

``change_seq`` is bumped on insert AND on every in-place edit, under the same
``SELECT ... FOR UPDATE`` on the parent task row that already serialises ``seq`` — so it costs no
new lock and cannot interleave. Clients poll ``since_change_seq`` and merge by ``id``.

## Why not ``updated_at``

A timestamp ties correctness to the clock. Two rows written inside one transaction share it, so
a cursor at that instant either re-delivers or skips depending on whether the comparison is
inclusive; and any clock adjustment reorders history. The counter has neither problem and reuses
a lock we already take.

## Backfill

Existing rows get ``change_seq = seq``: monotonic per task, distinct, and consistent with "no
edits have been observed yet". The first write after the migration continues from the task's
maximum, so no live client sees a cursor go backwards.

Revision ID: 052
Revises: 051
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "052"
down_revision = "051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_messages",
        sa.Column(
            "change_seq",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    # Seed from ``seq``: already per-task monotonic and distinct, so every
    # existing transcript starts with a coherent cursor rather than a table
    # full of zeroes that would make the first delta poll return everything.
    op.execute("UPDATE chat_messages SET change_seq = seq")
    op.create_index(
        "ix_chat_messages_task_change_seq",
        "chat_messages",
        ["task_id", "change_seq"],
    )


def downgrade() -> None:
    op.drop_index("ix_chat_messages_task_change_seq", table_name="chat_messages")
    op.drop_column("chat_messages", "change_seq")
