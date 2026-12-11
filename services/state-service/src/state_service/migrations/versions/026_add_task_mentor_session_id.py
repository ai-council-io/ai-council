"""Add ``mentor_session_id`` column to ``task``.

The mentor/worker dual-session workspace flow runs TWO independent
council-agent sessions per task: the existing ``session_id`` is the
WORKER session; this new column holds the MENTOR session id. Each is
resumed separately (``claude --resume``) so the mentor accumulates
whole-task supervisory context independently of the worker.

NULLable, VARCHAR(128) — same shape as ``session_id``. NULL until the
first mentor turn; cleared on re-clone. Written by
``SetTaskMentorSessionId``.

Revision ID: 026
Revises: 025
Create Date: 2026-06-04
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "026"
down_revision: str | None = "025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "task",
        sa.Column("mentor_session_id", sa.String(length=128), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("task", "mentor_session_id")
