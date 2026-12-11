"""Add ``analysis_jobs.repo_heads`` — per-repo analysed-head snapshot.

ADR-046 (M3.2): a multi-repo analysis covers N repositories, each at its own
head. The single ``commit_sha``-style watermark cannot express that, so the
job row records a JSON object ``{repo_name: head_sha}`` stamped by the
workflow on the final COMPLETED update. NULL for legacy jobs.

Revision ID: 034
Revises: 033
Create Date: 2026-07-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "034"
down_revision: str | None = "033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "analysis_jobs",
        sa.Column(
            "repo_heads",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("analysis_jobs", "repo_heads")
