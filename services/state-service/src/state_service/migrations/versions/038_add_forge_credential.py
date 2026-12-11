"""forge_credential — per-user forge OAuth-app credentials

Revision ID: 038
Revises: 037
Create Date: 2026-07-14

Per-user ``client_id`` (plaintext) + ``client_secret_enc`` (Fernet). Composite
PK ``(user_id, provider)`` mirrors ``user_oauth_token`` so an application and
the token it issued share a key. The instance ``base_url`` stays a single
``system_config`` row (one GitLab instance for now) and is NOT stored here.

The one-time move of any existing deployment-global
``forge.gitlab.client_id`` / ``forge.gitlab.client_secret`` into this table
happens as an idempotent boot step in ``state_service.main`` (the cipher is
available there to decrypt the stored ``client_id``), not in this migration.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "038"
down_revision: str | None = "037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PROVIDER_CHECK = "provider IN ('gitlab', 'github')"


def upgrade() -> None:
    op.create_table(
        "forge_credential",
        sa.Column(
            "user_id",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), primary_key=True, nullable=False),
        sa.Column("client_id", sa.String(255), nullable=False),
        sa.Column("client_secret_enc", sa.LargeBinary(), nullable=False),
        sa.Column("company_id", UUID(as_uuid=False), nullable=True),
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
        sa.CheckConstraint(_PROVIDER_CHECK, name="ck_forge_credential_provider"),
    )


def downgrade() -> None:
    op.drop_table("forge_credential")
