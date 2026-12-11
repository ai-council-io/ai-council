"""Add companies.disk_root (ADR-041 phase 8.2).

Per-company filesystem root prefix for the "Create Project from disk" browser.
NULL = no disk access (forge-only tenant); platform admins browse everything.

Revision ID: 0005
Revises: 0004
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "companies",
        sa.Column("disk_root", sa.String(length=1024), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("companies", "disk_root")
