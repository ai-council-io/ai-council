"""project_document_source — Google Drive folders bound to a project (ADR-055)

Revision ID: 040
Revises: 039
Create Date: 2026-07-15

A project owner binds one or more Drive folders to a project. Each binding is a
first-class row with its own ``owner_id`` (whose Google token the background
poll runs under) and its own poll state.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "040"
down_revision: str | None = "039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PROVIDER_CHECK = "provider IN ('google_drive')"


def upgrade() -> None:
    op.create_table(
        "project_document_source",
        sa.Column("id", UUID(as_uuid=False), primary_key=True, nullable=False),
        sa.Column(
            "project_id",
            UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("folder_id", sa.String(255), nullable=False),
        sa.Column("folder_name", sa.String(512), nullable=False, server_default=""),
        sa.Column(
            "owner_id",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "enabled", sa.Boolean(), nullable=False, server_default=sa.text("true"),
        ),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_poll_status", sa.String(32), nullable=False, server_default=""),
        sa.Column("last_poll_error", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(_PROVIDER_CHECK, name="ck_project_document_source_provider"),
    )
    op.create_index(
        "ix_project_document_source_project_id",
        "project_document_source",
        ["project_id"],
    )
    op.create_index(
        "ix_project_document_source_enabled",
        "project_document_source",
        ["enabled"],
    )


def downgrade() -> None:
    op.drop_index("ix_project_document_source_enabled", "project_document_source")
    op.drop_index("ix_project_document_source_project_id", "project_document_source")
    op.drop_table("project_document_source")
