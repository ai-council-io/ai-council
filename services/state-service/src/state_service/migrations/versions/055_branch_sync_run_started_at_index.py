"""Index the branch-sweep journal by time, for the install-wide reader (audit AF-340).

Until now the only read was "the latest pass of ONE project", served by
``ix_branch_sync_run_project_started``. The new ``ListBranchSyncRuns`` reads the journal
across projects and orders by ``started_at`` alone, which that composite index cannot lead
with, so every page would sort the whole table.

Size at the time of writing is 3552 rows and irrelevant; the growth is what decides. The
hourly sweep writes one row per project per fire — 27 projects on the live install, ~650 rows
a day — so a year of running puts the sort at a quarter of a million rows on a screen an
operator opens to answer "is anything failing right now".

Revision ID: 055
Revises: 054
"""

from __future__ import annotations

from alembic import op

revision = "055"
down_revision = "054"
branch_labels = None
depends_on = None

_INDEX = "ix_branch_sync_run_started_at"


def upgrade() -> None:
    op.create_index(_INDEX, "branch_sync_run", ["started_at"])


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="branch_sync_run")
