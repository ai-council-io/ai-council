"""``hook_machines``: what each computer last told Council about its hooks install (HK-7.4, HK-D11).

One row per person and computer: the person is the owner of the key the computer reported under,
the computer is a random id the installer made, never its name.

Revision ID: 084
Revises: 083
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "084"
down_revision: str | None = "083"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "hook_machines",
        sa.Column("user_id", UUID(as_uuid=False), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("machine_id", UUID(as_uuid=False), primary_key=True),
        sa.Column("company_id", UUID(as_uuid=False), nullable=True),
        sa.Column("platform", sa.String(128), nullable=False, server_default=""),
        sa.Column("os_name", sa.String(256), nullable=False, server_default=""),
        sa.Column("program", sa.Text(), nullable=False, server_default=""),
        sa.Column("self_update", sa.Text(), nullable=False, server_default=""),
        sa.Column("problems", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("agents", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("council_version", sa.String(64), nullable=False, server_default=""),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("hook_machines")
