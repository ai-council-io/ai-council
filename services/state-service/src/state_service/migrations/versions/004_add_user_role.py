"""Add role and last_login_at columns to users table.

Introduces role-based access control. Existing users are set to 'admin'
(the only existing user is the seeded administrator).

Revision ID: 004
Revises: 003
Create Date: 2026-04-08

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "004"
down_revision: str | None = "003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("role", sa.String(20), nullable=False, server_default="user"),
    )
    op.add_column(
        "users",
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
    )
    # All existing users become admins (only the seeded admin exists at this point).
    op.execute("UPDATE users SET role = 'admin'")


def downgrade() -> None:
    op.drop_column("users", "last_login_at")
    op.drop_column("users", "role")
