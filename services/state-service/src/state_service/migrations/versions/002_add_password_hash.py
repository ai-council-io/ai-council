"""Add password_hash to users.

Revision ID: 002
Revises: 001
Create Date: 2026-03-05

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "002"
down_revision: str | None = "001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("password_hash", sa.String(128), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("users", "password_hash")
