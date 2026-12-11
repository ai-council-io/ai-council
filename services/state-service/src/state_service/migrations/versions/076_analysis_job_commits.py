"""``analysis_jobs.commits`` — the commit each repository stood on as the run started (ADR-203).

``{repo_name: {"sha", "subject", "committed_at"}}``, written once by the run's "parsing" update.
NULL for jobs written before this column, and for a run that stopped before its clone step — the
analysis page reads NULL as "commit not recorded", never as a commit.

``repo_heads`` (migration 034) stays what it is: the clone heads of a COMPLETED run, which stamp
the batch watermark (ADR-046 M3.2).

Revision ID: 076
Revises: 075
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "076"
down_revision: str | None = "075"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("analysis_jobs", sa.Column("commits", JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("analysis_jobs", "commits")
