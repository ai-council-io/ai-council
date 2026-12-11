"""Add authz_audit (ADR-041 §3.2, phase 10.1).

Append-only audit log of authorization mutations (company / membership / role /
permission / role-assignment changes) plus sampled permission denials. No FK so
an audit row survives a hard-deleted entity.

Revision ID: 0006
Revises: 0005
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "authz_audit",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("company_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("target", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("before", postgresql.JSONB(), nullable=True),
        sa.Column("after", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_authz_audit_company_id", "authz_audit", ["company_id"])
    op.create_index("ix_authz_audit_created_at", "authz_audit", ["created_at"])
    op.create_index("ix_authz_audit_kind", "authz_audit", ["kind"])


def downgrade() -> None:
    op.drop_index("ix_authz_audit_kind", table_name="authz_audit")
    op.drop_index("ix_authz_audit_created_at", table_name="authz_audit")
    op.drop_index("ix_authz_audit_company_id", table_name="authz_audit")
    op.drop_table("authz_audit")
