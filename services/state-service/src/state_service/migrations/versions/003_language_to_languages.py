"""Replace language VARCHAR with languages JSONB.

Projects can contain multiple programming languages. Instead of a single
``language`` column the system now stores a ``languages`` JSON array that
is populated automatically during analysis.

Revision ID: 003
Revises: 002
Create Date: 2026-03-12

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = "003"
down_revision: str | None = "002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column("languages", JSONB, nullable=False, server_default="[]"),
    )
    # Migrate existing data: wrap single language into a JSON array.
    op.execute(
        "UPDATE projects SET languages = jsonb_build_array(language) "
        "WHERE language IS NOT NULL AND language != ''"
    )
    op.drop_column("projects", "language")


def downgrade() -> None:
    op.add_column(
        "projects",
        sa.Column("language", sa.String(50), nullable=False, server_default="python"),
    )
    op.execute(
        "UPDATE projects SET language = languages->>0 "
        "WHERE jsonb_array_length(languages) > 0"
    )
    op.drop_column("projects", "languages")
