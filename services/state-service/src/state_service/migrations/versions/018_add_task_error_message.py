"""Add ``error_message`` column to ``task``.

When ``TaskLifecycleWorkflow`` abandons a task (clone failure, agent
crash, missing branch, dispatch timeout) the UI used to show only
``status='abandoned'`` with no explanation. The reason was already
captured inside the workflow output but never persisted, so a user
who missed the live stream had no way to learn why.

This column lets ``update_task_state`` carry the abandon reason
through to the row. The UI renders it on the task page so the
workflow's diagnosis is visible after the fact.

Why TEXT (not VARCHAR(N)):
- Workflow errors include nested gRPC reasons + stack-trace excerpts.
  A 200-byte cap would truncate just the part that points at the
  root cause. The column stays NULLable for the happy path.

Revision ID: 018
Revises: 017
Create Date: 2026-05-03

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "018"
down_revision: str | None = "017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "task",
        sa.Column("error_message", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("task", "error_message")
