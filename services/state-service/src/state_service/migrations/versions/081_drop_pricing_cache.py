"""Drop ``pricing_cache``: the product keeps no prices (owner decision 2026-10-28).

A turn's spend is tokens by model and kind, as the vendor reports them; a task's budget is caps per kind
of token (`knowledge/decision/504bfc4e910c410599ed3b153eea3795`). The table held list rates — seeded from a
vendored snapshot and refreshed daily from LiteLLM — for a cost nobody is billed by. Its rows are derived
from public tables, so nothing is lost: the downgrade recreates the table empty, and the next seed or
refresh (on the code that had them) would fill it again.

Revision ID: 081
Revises: 080
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "081"
down_revision: str | None = "080"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.drop_table("pricing_cache")


def downgrade() -> None:
    op.create_table(
        "pricing_cache",
        sa.Column("provider", sa.String(64), primary_key=True),
        sa.Column("model", sa.String(255), primary_key=True),
        sa.Column("input_cost_per_token", sa.Float(), nullable=False),
        sa.Column("output_cost_per_token", sa.Float(), nullable=False),
        sa.Column("cache_creation_input_token_cost", sa.Float(), nullable=True),
        sa.Column("cache_read_input_token_cost", sa.Float(), nullable=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("source IN ('litellm', 'vendored')", name="ck_pricing_cache_source"),
    )
