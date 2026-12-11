"""Add git forge OAuth + installation + PKCE state + push credential cache tables.

T1.1 of the workspace roadmap, `knowledge/note/22e46db9d2f748d8b6475262d79d8eba`
(ADR-024). Four tables backing the forge integration:

* ``user_oauth_token`` — per-user per-provider OAuth tokens (encrypted at rest).
  Composite PK ``(user_id, provider)`` — natural for row-level lock during
  rotating-refresh (GitLab). ``access_token_enc`` / ``refresh_token_enc`` are
  opaque bytes produced by the application-side encryption layer; the DB stores
  ciphertext only.
* ``forge_installation`` — GitHub App installation records; will usually be
  empty for GitLab. One user may have multiple installations across providers,
  so we carry a surrogate UUID PK and a ``UNIQUE(provider, installation_id)``.
* ``oauth_state`` — PKCE + CSRF-state nonce table consumed at the OAuth
  callback. ``pkce_verifier`` is nullable because GitHub App flow does not use
  PKCE. Row is stamped with ``consumed_at`` at first use; a janitor can prune
  by ``created_at``.
* ``forge_push_credential_cache`` — short-lived ``git push`` credentials
  issued to VM-agents through ``GetPushCredential`` RPC (composite PK
  ``(user_id, repo_id)``, janitor drops rows by ``expires_at``).

Provider is a plain ``VARCHAR(32)`` with a ``CHECK`` constraint rather than
a Postgres ENUM. Rationale: ENUM values cannot be dropped after a row ever
references them, CHECK is trivially evolvable, and DML diff-ability is
higher — worth the tiny runtime cost.

Revision ID: 007
Revises: 006
Create Date: 2026-04-21

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "007"
down_revision: str | None = "006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_PROVIDER_CHECK = "provider IN ('gitlab', 'github')"


def upgrade() -> None:
    op.create_table(
        "user_oauth_token",
        sa.Column(
            "user_id",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), primary_key=True, nullable=False),
        sa.Column("access_token_enc", sa.LargeBinary(), nullable=False),
        sa.Column("refresh_token_enc", sa.LargeBinary(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "scopes",
            ARRAY(sa.String()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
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
        sa.CheckConstraint(_PROVIDER_CHECK, name="ck_user_oauth_token_provider"),
    )

    op.create_table(
        "forge_installation",
        sa.Column("id", UUID(as_uuid=False), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("installation_id", sa.String(128), nullable=False),
        sa.Column("repos", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(_PROVIDER_CHECK, name="ck_forge_installation_provider"),
        sa.UniqueConstraint(
            "provider",
            "installation_id",
            name="uq_forge_installation_provider_install",
        ),
    )
    op.create_index(
        "ix_forge_installation_user_id",
        "forge_installation",
        ["user_id"],
    )

    op.create_table(
        "oauth_state",
        sa.Column("state", sa.String(128), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("pkce_verifier", sa.String(128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(_PROVIDER_CHECK, name="ck_oauth_state_provider"),
    )
    op.create_index(
        "ix_oauth_state_created_at",
        "oauth_state",
        ["created_at"],
    )

    op.create_table(
        "forge_push_credential_cache",
        sa.Column(
            "user_id",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("repo_id", sa.String(255), primary_key=True, nullable=False),
        sa.Column("short_token_enc", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_forge_push_credential_expires_at",
        "forge_push_credential_cache",
        ["expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_forge_push_credential_expires_at",
        table_name="forge_push_credential_cache",
    )
    op.drop_table("forge_push_credential_cache")
    op.drop_index("ix_oauth_state_created_at", table_name="oauth_state")
    op.drop_table("oauth_state")
    op.drop_index("ix_forge_installation_user_id", table_name="forge_installation")
    op.drop_table("forge_installation")
    op.drop_table("user_oauth_token")
