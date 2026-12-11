"""Add ``name`` column to ``task``.

User-editable optional task name. NULL means "no name set" — the UI
renders "Untitled task" placeholder in that case and falls back to
``project · branch`` as the secondary identifier in lists / tabs /
sidebar. Once the user names the task, the column carries that string
verbatim.

Why NULLable:
- Existing tasks created before this migration have no name; NULL
  expresses "never named" cleanly. Empty string would conflate
  "absent" with "explicitly set to empty".
- The UI rename dialog enforces 1..200 chars on input, so once the
  column carries a non-NULL value it stays non-empty (no "set then
  clear" flow exposed to operators).

Why VARCHAR(200):
- Comfortably accommodates a one-line task title without becoming a
  free-form description field. Mirrors the GitHub PR title cap.

Revision ID: 017
Revises: 016
Create Date: 2026-05-02

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "017"
down_revision: str | None = "016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "task",
        sa.Column("name", sa.String(200), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("task", "name")
