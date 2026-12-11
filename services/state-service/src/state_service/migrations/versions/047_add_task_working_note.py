"""task.working_note — the agent's "where am I, mid-task" area (AM-12.1)

Revision ID: 047
Revises: 046
Create Date: 2026-08-14

Neither conventions nor knowledge entries are this place. A convention is authored
intent delivered on a pattern match; a knowledge entry is verified truth written
deliberately. Neither holds "what I am in the middle of", and the project's own
`feedback_deferred_handoff` rule — put deferred work in ≥2 durable places — is a
workaround for the absence of exactly this.

Columns on `task` rather than a table of their own: the note is one row per task,
lives and dies with it, and a separate table would buy nothing but a join. The
task's own cascade already deletes it, so the note cannot outlive its task.

TEXT rather than VARCHAR(4000): the bound belongs in `ai_council_shared.task_note`,
where the refusal can explain itself with both numbers. A database-level cut would
truncate the agent's work silently, which is the one behaviour that block rejects.

`working_note_updated_at` is not decoration — AM-12.2 mixes this note into every
session of the task, and a reader deciding whether to trust "where we left off"
needs to know how old it is.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "047"
down_revision = "046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("task", sa.Column("working_note", sa.Text(), nullable=True))
    op.add_column(
        "task",
        sa.Column("working_note_updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("task", "working_note_updated_at")
    op.drop_column("task", "working_note")
