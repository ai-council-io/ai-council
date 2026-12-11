"""Drop ``contradiction_judge_run`` — the contradiction judge is removed (KC-2.21, R-KR-43).

The judge and the nightly curator sweep that dispatched it are gone; nothing writes this journal
and nothing reads it. A pair of entries that say opposite things is now the knowledge review's
pair task ("a new entry resembles an old one"), whose outcome is a mark beside the entry, so the
journal has no successor to hand its rows to.

The downgrade recreates the empty table with the shape migration 050 gave it: the rows are not
recoverable, and a downgrade that pretended otherwise would be the wrong promise.

Revision ID: 075
Revises: 074
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "075"
down_revision: str | None = "074"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index(
        "ix_contradiction_judge_run_project_started",
        table_name="contradiction_judge_run",
    )
    op.drop_table("contradiction_judge_run")


def downgrade() -> None:
    op.create_table(
        "contradiction_judge_run",
        sa.Column("id", UUID(as_uuid=False), primary_key=True),
        sa.Column(
            "project_id",
            UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("trigger", sa.String(16), nullable=False, server_default="schedule"),
        sa.Column("triggered_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("candidates", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("verdicts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("links", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deferred", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("problem", sa.Text(), nullable=False, server_default=""),
        sa.Column("corrected", sa.Boolean(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('succeeded', 'failed')",
            name="ck_contradiction_judge_run_status",
        ),
        sa.CheckConstraint(
            "trigger IN ('schedule', 'manual')",
            name="ck_contradiction_judge_run_trigger",
        ),
    )
    op.create_index(
        "ix_contradiction_judge_run_project_started",
        "contradiction_judge_run",
        ["project_id", "started_at"],
    )
