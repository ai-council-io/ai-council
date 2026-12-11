"""Add ``session_id`` column to ``task`` (P6.5, T6.10.e).

Stores the runner-side session identifier reported by the first
``session_started`` event of a workspace ``RunPrompt`` op. Subsequent
``RunPrompt`` ops for the same task carry this verbatim so the runner
resumes (claude ``--resume``, codex thread continuation, gemini
session re-attach) with full conversation context.

Why NULL-able:
- Tasks created before the first prompt have no session yet — empty
  string would muddy "no prompt yet" with "session reset to empty";
  NULL keeps the two states distinct.
- Re-clone workflows (T2.6) reset the on-disk session — the orchestrator
  clears the column to NULL via ``SetTaskSessionId(session_id="")``,
  which the repo translates to ``UPDATE task SET session_id = NULL``.

Why VARCHAR(128):
- Claude session ids are 36-char UUIDs; Codex thread ids are similar;
  Gemini session ids fit comfortably under 64 chars in practice.
  128 leaves headroom for vendor changes without touching the schema.

Revision ID: 015
Revises: 014
Create Date: 2026-04-27

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "015"
down_revision: str | None = "014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "task",
        sa.Column("session_id", sa.String(128), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("task", "session_id")
