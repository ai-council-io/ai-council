"""Add ``analysis_jobs.notices`` — what a run tells its reader that is not a failure.

A job had one channel, ``error_message``, and the UI reads a non-empty one as "this run is
incomplete — fix it and run again". A knowledge rebind that advanced its frontier and stopped at
its budget (ADR-137) had nowhere else to go, so every analysis of a large project turned amber
with nothing for anyone to fix (ai-council 2026-09-29: 184 of 1 949 entries, a healthy pass).
``notices`` is the second channel: stated on the job, never deciding its status.

A JSON array of strings, NULL for jobs written before it existed — read as "no notices", which
is what those jobs had.

Revision ID: 073
Revises: 072
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "073"
down_revision: str | None = "072"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "analysis_jobs",
        sa.Column("notices", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("analysis_jobs", "notices")
