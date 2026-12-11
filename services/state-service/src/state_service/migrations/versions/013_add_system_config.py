"""Add ``system_config`` table for runtime-editable Council config (T1.11.a, P1.11).

Replaces boot-time env vars for GitLab OAuth App and GitHub App credentials
with a runtime-editable table — closes the deployment gap that has kept
``forge-service`` out of ``infrastructure/docker-compose.yml`` since
T1.5.f (see knowledge decision
``forge-service-boot-time-config-is-a-design-dead-end``).

Schema:

* ``key VARCHAR(128) PRIMARY KEY`` — namespaced (``forge.gitlab.client_id``
  etc.).  The application-level allowlist
  (``state_service.system_config_rpcs.SUPPORTED_SYSTEM_CONFIG_KEYS``) is the public
  contract; the column width is a safety net.
* ``value_enc BYTEA NOT NULL`` — Fernet ciphertext.  Plaintext never
  reaches the column; encryption is applied in
  ``state_service.servicer`` using the same
  ``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS`` keyring forge-service uses for
  ``user_oauth_token``.
* ``updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`` — last write.
* ``updated_by UUID REFERENCES users(id) ON DELETE SET NULL`` — surfaces
  who configured the value in the admin UI status badge.

Why no separate ``created_at``: every Set is an upsert.  The first write
is indistinguishable from a re-write at the schema level — callers care
about "when was this last touched", which ``updated_at`` already answers.

Why ON DELETE SET NULL rather than CASCADE: deleting the admin who set
GitLab credentials must not blow away those credentials; the surviving
row keeps the deployment functional and the missing actor surfaces as
"updated_by: null" in the admin UI.

Revision ID: 013
Revises: 012
Create Date: 2026-04-25

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "013"
down_revision: str | None = "012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "system_config",
        sa.Column("key", sa.String(128), primary_key=True),
        sa.Column("value_enc", sa.LargeBinary, nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_by",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_table("system_config")
