"""Journal of contradiction-judging runs (audit AF-127 / AF-128).

The contradiction judge is the fourth background job of this product and the only one whose
outcome had nowhere to land. Its activity returns `corrected` and `attempts` on every run, the
nightly sweep reads them, and they died in a log line — the same one-hop-short defect migration
048 added those two columns to the ingest journals to end, arrived at from the other side.

## Why a table rather than counters on the sweep's result

Two readers, and neither is served by a number that only exists during a run.

The **operator** can now START a judging run from the Knowledge screen, and a button with
nowhere to look afterwards is a blind button: "started" is a complete answer only when it can be
followed. That is the same pairing the history seed got in AF-3 — a starter and a journal, in one
change, because either alone is half a feature.

The **product** needs the rate: what share of judging runs needed a second pass. That question is
asked across runs, so it cannot be answered by a value that lives for the length of one.

## Why keyed on the project

Unlike `document_ingest_run` and `ticket_ingest_run`, which key on the source row they walked,
the judge's unit of work is the project's whole knowledge base: its candidate pairs are a
by-product of the clustering the curator has just done, and there is no smaller thing to attribute
a run to.

## Why `corrected` is nullable

Migration 048's argument, unchanged: a row written before the measurement existed has no answer,
and NULL says exactly that. `DEFAULT false` would claim "measured, no correction was needed" for
the whole history — the fabricated fact migration 007 declined to write.

Revision ID: 050
Revises: 049
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "050"
down_revision = "049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "contradiction_judge_run",
        sa.Column("id", UUID(as_uuid=False), primary_key=True),
        sa.Column(
            "project_id",
            UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "trigger", sa.String(16), nullable=False, server_default="schedule",
        ),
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


def downgrade() -> None:
    op.drop_index(
        "ix_contradiction_judge_run_project_started",
        table_name="contradiction_judge_run",
    )
    op.drop_table("contradiction_judge_run")
