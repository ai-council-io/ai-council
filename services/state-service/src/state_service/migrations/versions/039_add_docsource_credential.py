"""docsource_credential + widen OAuth provider CHECK for Google Drive (ADR-055)

Revision ID: 039
Revises: 038
Create Date: 2026-07-15

Per-user Google OAuth-app credentials (``client_id`` plaintext +
``client_secret_enc`` Fernet), the document-source analogue of
``forge_credential``. Composite PK ``(user_id, provider)`` with provider fixed
to ``google_drive``.

The issued Google OAuth token itself REUSES the existing ``user_oauth_token``
table and the ``oauth_state`` nonce table (provider = ``google_drive``), so
this migration also widens their provider CHECK constraints from the
forge-only set to include ``google_drive``. Widening a CHECK is backwards
compatible — every existing row already satisfies the narrower predicate.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "039"
down_revision: str | None = "038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DOCSOURCE_PROVIDER_CHECK = "provider IN ('google_drive')"
_FORGE_ONLY = "provider IN ('gitlab', 'github')"
_FORGE_PLUS_DOCSOURCE = "provider IN ('gitlab', 'github', 'google_drive')"

# (table, constraint name) pairs whose provider CHECK is widened.
_WIDENED = (
    ("user_oauth_token", "ck_user_oauth_token_provider"),
    ("oauth_state", "ck_oauth_state_provider"),
)


def upgrade() -> None:
    op.create_table(
        "docsource_credential",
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
        sa.CheckConstraint(
            _DOCSOURCE_PROVIDER_CHECK, name="ck_docsource_credential_provider",
        ),
    )

    for table, name in _WIDENED:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, _FORGE_PLUS_DOCSOURCE)


def downgrade() -> None:
    # Restore the forge-only CHECK. Any google_drive rows must be removed first
    # (a downgrade with live Google tokens would violate the narrower predicate).
    op.execute("DELETE FROM oauth_state WHERE provider = 'google_drive'")
    op.execute("DELETE FROM user_oauth_token WHERE provider = 'google_drive'")
    for table, name in _WIDENED:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, _FORGE_ONLY)

    op.drop_table("docsource_credential")
