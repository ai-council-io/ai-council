"""Add ``vector_reconcile`` — what the vector index reconcile did (ADR-191).

One row a pass, and only two survive the next pass: the latest, and the latest that removed
something. ``collections`` is the per-collection tally as the pass sent it; ``removed`` is its sum,
so the latest removal is found without reading every tally.

Revision ID: 074
Revises: 073
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "074"
down_revision: str | None = "073"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vector_reconcile",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failure", sa.Text(), nullable=False, server_default=""),
        sa.Column("removed", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column(
            "collections", postgresql.JSONB(astext_type=sa.Text()), nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_table("vector_reconcile")
