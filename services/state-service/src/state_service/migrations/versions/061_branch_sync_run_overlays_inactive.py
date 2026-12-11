"""Count the stale overlays a branch sweep did not order because their line of work ended.

A stale overlay of a MERGED branch, or of a branch no clone has ever shown (``observed =
'false'``), is not work: a merged branch's ref usually leaves the clone with the merge, and an
unpushed one never had a tree to export. The sweep used to order them anyway, the planner
skipped each without a word, and northwind's queue read "0 of 5 rebuilt" on every pass for days
(prod 2026-09-17) while every live branch behind those five waited.

graph-service now leaves them out of the work list and counts them. This column is where the
count lands, so the journal and the branches screen can say what the queue excluded and why —
beside ``overlays_deferred`` and ``overlays_dormant``, which answer the same question for the
budget and the activity window.

No backfill: a row written before this change never measured the number, and 0 for those rows
is what the default says. It is not a claim that nothing was excluded then.

Revision ID: 061
Revises: 060
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "061"
down_revision = "060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "branch_sync_run",
        sa.Column("overlays_inactive", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("branch_sync_run", "overlays_inactive")
