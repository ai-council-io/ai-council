"""Add settings JSONB column to users table.

Stores per-user preferences (e.g. draft mode, UI settings) as a JSON
object.  Existing rows get an empty object as default.

Revision ID: 005
Revises: 004
Create Date: 2026-04-16

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = "005"
down_revision: str | None = "004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("settings", JSONB, nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("users", "settings")
