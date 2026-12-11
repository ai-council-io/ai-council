"""Journal of knowledge-seeding runs, one row per repository attempt (AM-11.3, audit AF-3).

The seed walks a repository's merged-MR history and writes knowledge drafts. It existed with no
caller at all: registered in the worker, startable only by hand in Temporal. Giving it a starter
raised the question of where "have I done this yet" lives, and this table is the answer.

## Why a table rather than a marker column on ``repositories``

Two readers need it, and they need different things from it.

The **sweep** needs eligibility: which forge repositories have no successful seed, and which
failed long enough ago to be worth retrying. A boolean column answers the first and not the
second, and a forge that is down would then be re-walked every fire.

The **administrator** needs the outcome, in the UI, per the project's own rule that operational
status must not live only in container logs. ``skipped_over_cap`` exists specifically so a
truncated sweep cannot read as a complete one — a field worth nothing while there is nowhere to
read it.

Append-only serves both: a repository that failed, was retried and then succeeded keeps its whole
story, and "never attempted" stays distinguishable from "attempted at 04:00 and failed".

Revision ID: 049
Revises: 048
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "049"
down_revision = "048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_seed_run",
        sa.Column("id", UUID(as_uuid=False), primary_key=True),
        sa.Column(
            "project_id",
            UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "repository_id",
            UUID(as_uuid=False),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), nullable=False, server_default=""),
        sa.Column("provider_repo_id", sa.String(255), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("captured", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("already_captured", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_units", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_over_cap", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("triggered_by", sa.String(64), nullable=False, server_default="sweep"),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('succeeded', 'failed')",
            name="ck_knowledge_seed_run_status",
        ),
    )
    op.create_index(
        "ix_knowledge_seed_run_project_id", "knowledge_seed_run", ["project_id"],
    )
    # The eligibility query asks "latest row for this repository" for every forge repository
    # on every sweep fire.
    op.create_index(
        "ix_knowledge_seed_run_repo_started",
        "knowledge_seed_run",
        ["repository_id", "started_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_knowledge_seed_run_repo_started", table_name="knowledge_seed_run")
    op.drop_index("ix_knowledge_seed_run_project_id", table_name="knowledge_seed_run")
    op.drop_table("knowledge_seed_run")
