"""Initial schema — task_diff_snapshot audit table (T-WD-004, ADR-034).

This service intentionally lives in its own database
(``ai_council_task_workspace``).  The single table here records WHEN
we observed each (head_sha, working_tree_hash) identity for a task —
it does NOT hold the diff body; Redis owns that.  Postgres exists
solely so post-merge tooling can answer «what working-tree state was
attached to that MR?» without depending on the cache surviving.

Schema rationale:

* ``id``                  — surrogate UUID, application-generated.
* ``task_id``             — UUID matching ``state-service.task.id``.
  No FK across DBs (database-per-service per ADR-010); cross-DB
  referential integrity stays at the application layer.
* ``head_sha``            — VARCHAR(64) accommodates SHA-1 hex (40)
  and future SHA-256 (64), same width state-service uses for
  ``task.base_commit``.
* ``working_tree_hash``   — sha256 hex over ``git status --porcelain -z``
  on the agent side; identical hashes mean the working tree is
  unchanged from the prior observation.
* ``captured_at``         — TIMESTAMPTZ default ``now()``.

Indexes / constraints:

* ``ix_task_diff_snapshot_task_id``        — every UI query starts
  «for this task, show me the most-recent snapshot», so this index
  backs the dashboard list.
* ``ix_task_diff_snapshot_captured_at``    — secondary sort key for
  «recent activity across all tasks» (admin / metrics use case).
* ``uq_task_diff_snapshot_identity``       — UNIQUE on
  ``(task_id, head_sha, working_tree_hash)``: lets the repository's
  ``ON CONFLICT DO NOTHING`` insert collapse duplicate observations
  into a single row (cache evicted but agent's working tree did not
  actually change).

Revision ID: 001
Revises:
Create Date: 2026-05-02

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "task_diff_snapshot",
        sa.Column("id", UUID(as_uuid=False), primary_key=True, nullable=False),
        sa.Column("task_id", UUID(as_uuid=False), nullable=False),
        sa.Column("head_sha", sa.String(64), nullable=False),
        sa.Column("working_tree_hash", sa.String(64), nullable=False),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "task_id",
            "head_sha",
            "working_tree_hash",
            name="uq_task_diff_snapshot_identity",
        ),
    )
    op.create_index(
        "ix_task_diff_snapshot_task_id",
        "task_diff_snapshot",
        ["task_id"],
    )
    op.create_index(
        "ix_task_diff_snapshot_captured_at",
        "task_diff_snapshot",
        ["captured_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_task_diff_snapshot_captured_at",
        table_name="task_diff_snapshot",
    )
    op.drop_index(
        "ix_task_diff_snapshot_task_id",
        table_name="task_diff_snapshot",
    )
    op.drop_table("task_diff_snapshot")
