"""``scan_council_key``: the key api-gateway signs its answers to off-host scan workers with (ADR-237).

One row per installation (``id = 1``), made by the first caller that finds none. The private seed is
stored under the ``system_config`` cipher; the public half is plain, since workers and the
administrator's screen show it.

Revision ID: 086
Revises: 085
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "086"
down_revision: str | None = "085"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "scan_council_key",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("private_key_enc", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("id = 1", name="ck_scan_council_key_single_row"),
        sa.CheckConstraint("octet_length(public_key) = 32", name="ck_scan_council_key_public_key_size"),
    )


def downgrade() -> None:
    op.drop_table("scan_council_key")
