"""Journal of branch sweeps, one row per project pass (audit AF-204).

## Why the sweep stopped waiting, and why that needed a table

``BranchOverlaySweepWorkflow`` awaited each project's ``SyncBranchesWorkflow``. Not out of
caution — it needed the child's RESULT, because ``overlays_deferred`` and ``overlays_dormant``
say how much the per-fire budget held back, and a pass that rebuilt five overlays out of ninety
must not read as "five branches lag".

Measured on the live stand: with 19 projects and one carrying 777 branches, a fire took about an
hour against an hourly interval, and the schedule's ``SKIP`` policy then dropped the next one
outright. The freshness of every other project waited on the slowest.

The sweep now starts each project and walks away — the same shape the analysis pipeline already
uses for the same child, with the same deterministic workflow id absorbing a second request. So
the fire is seconds and no fire is skipped. What that costs is the aggregate, which used to exist
only inside the awaited return value; this table is where it lands instead.

## Why append-only, and why every trigger writes one

Three things start a branch sweep: the schedule, an analysis, and a person pressing the button.
A row per pass with the trigger named keeps "the automatic pass has not run since Tuesday"
distinguishable from "somebody swept it by hand ten minutes ago" — a single latest-state column
would collapse the two, and the screen would then report a human's click as system freshness.

Revision ID: 051
Revises: 050
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "051"
down_revision = "050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "branch_sync_run",
        sa.Column("id", UUID(as_uuid=False), primary_key=True),
        sa.Column(
            "project_id",
            UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("trigger", sa.String(64), nullable=False, server_default="sweep"),
        sa.Column("repos_synced", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("branches_upserted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("edges_written", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("marked_deleted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("overlays_recomputed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("overlays_deferred", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("overlays_dormant", sa.Integer(), nullable=False, server_default="0"),
        # Named, never folded into a count: a refusal means the graph protected itself from an
        # empty report, and hiding it behind a zero is what makes a wrong picture look right.
        sa.Column("refused", JSONB, nullable=False, server_default="[]"),
        sa.Column("errors", JSONB, nullable=False, server_default="[]"),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    # The screen asks "the latest pass for this project", and the sweep writes one row per
    # project per fire.
    op.create_index(
        "ix_branch_sync_run_project_started",
        "branch_sync_run",
        ["project_id", "started_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_branch_sync_run_project_started", table_name="branch_sync_run")
    op.drop_table("branch_sync_run")
