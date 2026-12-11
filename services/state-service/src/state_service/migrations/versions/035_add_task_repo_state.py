"""Add ``tasks.repo_state`` — per-repo working state of a multi-repo task.

ADR-046 (M5.1): a task on a multi-repo project prepares EVERY repository in
its stand; the per-repo anchors (base commit, base branch actually used)
live in one JSONB object ``{repo_name: {"base_commit": ..., "base_branch":
...}}``. NULL for legacy single-repo tasks (their anchor stays in
``base_commit``/``stand_path``).

Revision ID: 035
Revises: 034
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "035"
down_revision = "034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "task",
        sa.Column("repo_state", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("task", "repo_state")
