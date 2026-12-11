"""Add ``projects.last_batch_sha`` + ``last_batch_at`` for nightly batch dedup (T11.3.b, ADR-027).

The nightly batch sweep (``NightlyBatchAnalysisSweepWorkflow``, T11.3.a) skips a
forge project whose graph hasn't changed since its last successful batch run.

Signal — per-project SHA high-watermark
========================================

The batch child (``AnalyzeProjectWorkflow(mode="batch")``) stamps the analysed
head SHA into ``last_batch_sha`` (+ ``last_batch_at`` timestamp) ONLY on
successful completion. The sweep then skips a project when
``last_polled_sha == last_batch_sha`` (and both non-empty). A forge project's
code graph only changes when its main branch advances — hot analysis re-runs on
push (T11.2) — so an unchanged head SHA since the last batch means the batch
layers (L4/L5/L7/L8/L9/L10) would produce identical output.

This is the textbook incremental high-watermark pattern:
  * watermark written AFTER success → a crashed/failed batch leaves the old
    value, so the next nightly run retries (no false-skip on failure);
  * NULL watermark = "never batched" → never skipped (first run is a full run);
  * per-project key → no cross-project SHA collision (the SonarQube parallel-CI
    shared-SHA footgun does not apply).

The skip is conservative by construction: it fires only on a proven SHA match,
so the only failure mode is a redundant run (wasteful, safe), never stale data.

Why nullable
============

Existing rows backfill to NULL — no DML. NULL is the "never batched" sentinel
that forces a full run. ``provider='local'`` rows (read-only, static graph) are
not swept and keep NULL forever.

Why ``last_batch_at`` too
=========================

Operator/UI observability of the dedup decision ("last batched at …") and it
directly feeds the T11.4 "Metrics as of <timestamp>" quality-page banner —
added here so T11.4 needs no second migration.

Revision ID: 022
Revises: 021
Create Date: 2026-05-28
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "022"
down_revision: str | None = "021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column("last_batch_sha", sa.String(64), nullable=True),
    )
    op.add_column(
        "projects",
        sa.Column("last_batch_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("projects", "last_batch_at")
    op.drop_column("projects", "last_batch_sha")
