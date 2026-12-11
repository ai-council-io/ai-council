"""``scan_worker_keys``: the public keys of the off-host scan workers an administrator trusts (ADR-237).

A worker makes its own key pair and prints the public half; an administrator pastes it, and from then
on the gateway knows the worker by the signature of its requests. A revoked key keeps its row, so who
trusted it and who took that back stays readable; only one live row per fingerprint may exist.

Revision ID: 085
Revises: 084
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "085"
down_revision: str | None = "084"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "scan_worker_keys",
        sa.Column("id", UUID(as_uuid=False), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("signing_key", sa.LargeBinary(), nullable=False),
        sa.Column("sealing_key", sa.LargeBinary(), nullable=False),
        sa.Column("label", sa.String(200), nullable=False, server_default=""),
        sa.Column("added_by", UUID(as_uuid=False), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("revoked_by", UUID(as_uuid=False), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("octet_length(signing_key) = 32", name="ck_scan_worker_keys_signing_key_size"),
        sa.CheckConstraint("octet_length(sealing_key) = 32", name="ck_scan_worker_keys_sealing_key_size"),
    )
    op.create_index(
        "uq_scan_worker_keys_live_fingerprint",
        "scan_worker_keys",
        ["fingerprint"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_scan_worker_keys_live_fingerprint", table_name="scan_worker_keys")
    op.drop_table("scan_worker_keys")
