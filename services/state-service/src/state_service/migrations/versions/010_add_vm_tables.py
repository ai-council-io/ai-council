"""Add developer_vm + vm_agent_token tables (T3.2, ADR-025).

Two tables backing the workspace-mode agent foundation:

* ``developer_vm`` — one row per VM a developer has enrolled via the
  ``Settings → Developer VMs`` flow (T3.3). Tracks the enrollment
  lifecycle (``pending`` → ``online`` / ``offline`` → ``revoked``) and
  the timestamps operators reason about. ``metadata`` is a JSONB catch-all
  for install-script-reported fields (OS version, CPU count, hostname) —
  kept opaque at the DB layer so schema churn on the agent side doesn't
  require another migration.
* ``vm_agent_token`` — ledger of issued JWTs, keyed by the token's ``jti``
  claim. Revocation happens by setting ``revoked_at`` (never DELETE — an
  audit trail is mandatory for security-adjacent data per ADR-023
  durability framing). Scopes stored as ``TEXT[]`` so future route gates
  can compare with ``= ANY(...)`` against a subset.

Provider/enrollment status vocabulary uses ``VARCHAR + CHECK`` rather
than a Postgres ENUM — same reasoning as migrations 007/008:
evolvability, DML diff-ability, no permanent ENUM value retention.

Revision ID: 010
Revises: 009
Create Date: 2026-04-23

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "010"
down_revision: str | None = "009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_ENROLLMENT_STATUS_CHECK = (
    "enrollment_status IN ('pending', 'online', 'offline', 'revoked')"
)


def upgrade() -> None:
    op.create_table(
        "developer_vm",
        sa.Column("id", UUID(as_uuid=False), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Free-form label the developer picks in the UI. Not unique — two
        # VMs named ``laptop`` belonging to different users are legitimate.
        sa.Column("name", sa.String(255), nullable=False),
        # Lifecycle. ``pending`` = token issued, agent has not reported in yet.
        # Transitions to ``online`` on first ControlChannel stream open (T3.4),
        # to ``offline`` when the stream drops, to ``revoked`` when the operator
        # explicitly revokes — terminal state; a new row is created on re-add.
        sa.Column(
            "enrollment_status",
            sa.String(32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "first_connected_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "revoked_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        # Opaque JSON blob for agent-reported metadata (os, kernel, CPU, …).
        sa.Column(
            "metadata",
            JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            _ENROLLMENT_STATUS_CHECK, name="ck_developer_vm_enrollment_status",
        ),
    )
    op.create_index(
        "ix_developer_vm_user_id", "developer_vm", ["user_id"],
    )
    op.create_index(
        "ix_developer_vm_last_seen_at", "developer_vm", ["last_seen_at"],
    )

    op.create_table(
        "vm_agent_token",
        # JWT ``jti`` claim — opaque string chosen by the mint helper.
        # PK on this column so revocation lookups are O(1). String size
        # matches the PyJWT convention (ULID/UUIDv4 hex); 128 chars keeps
        # headroom if a future claim shape widens it.
        sa.Column("token_jti", sa.String(128), primary_key=True, nullable=False),
        sa.Column(
            "vm_id",
            UUID(as_uuid=False),
            sa.ForeignKey("developer_vm.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Granted scopes (e.g. {'exec', 'dev_server', 'analysis'}). Empty
        # array default so a minted token with no scopes is still a valid
        # row and the revocation flow doesn't NPE on nullable input.
        sa.Column(
            "scopes",
            ARRAY(sa.String()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "issued_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        # Revocation marker — never DELETE a row; audit trail preserved.
        sa.Column(
            "revoked_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_vm_agent_token_vm_id", "vm_agent_token", ["vm_id"],
    )
    op.create_index(
        "ix_vm_agent_token_user_id", "vm_agent_token", ["user_id"],
    )
    # Supports the janitor sweep that prunes expired + revoked rows.
    op.create_index(
        "ix_vm_agent_token_expires_at", "vm_agent_token", ["expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_vm_agent_token_expires_at", table_name="vm_agent_token")
    op.drop_index("ix_vm_agent_token_user_id", table_name="vm_agent_token")
    op.drop_index("ix_vm_agent_token_vm_id", table_name="vm_agent_token")
    op.drop_table("vm_agent_token")
    op.drop_index("ix_developer_vm_last_seen_at", table_name="developer_vm")
    op.drop_index("ix_developer_vm_user_id", table_name="developer_vm")
    op.drop_table("developer_vm")
