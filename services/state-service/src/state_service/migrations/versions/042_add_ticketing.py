"""ticketing backend — credential, project binding, ticket watermark, journal

Revision ID: 042
Revises: 041
Create Date: 2026-07-15

ADR-056. The ticketing analogue of the docsource backend (migrations 039-041),
substituting a Redmine per-user API key for the Google OAuth application:

* ``ticket_credential`` — per-user Redmine API key (Fernet ``api_key_enc``) +
  instance ``base_url``, keyed on ``(user_id, provider)`` with provider fixed to
  ``redmine`` (mirrors ``docsource_credential``, but no OAuth token reuse).
* ``project_ticket_source`` — a Redmine project bound to an AI Council project,
  with its own ``owner_id`` and poll state plus a ``sync_cursor`` incremental
  ``updated_on`` watermark (mirrors ``project_document_source``).
* ``ticket_record`` — per-issue fingerprint watermark + distill status
  (mirrors ``document_source_file``).
* ``ticket_ingest_run`` — append-only distill journal surfaced in the UI
  (mirrors ``document_ingest_run``).
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "042"
down_revision: str | None = "041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PROVIDER_CHECK = "provider IN ('redmine')"


def upgrade() -> None:
    op.create_table(
        "ticket_credential",
        sa.Column(
            "user_id",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), primary_key=True, nullable=False),
        sa.Column("api_key_enc", sa.LargeBinary(), nullable=False),
        sa.Column("base_url", sa.String(512), nullable=False, server_default=""),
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
        sa.CheckConstraint(_PROVIDER_CHECK, name="ck_ticket_credential_provider"),
    )

    op.create_table(
        "project_ticket_source",
        sa.Column("id", UUID(as_uuid=False), primary_key=True, nullable=False),
        sa.Column(
            "project_id",
            UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("base_url", sa.String(512), nullable=False),
        sa.Column("project_identifier", sa.String(255), nullable=False),
        sa.Column(
            "owner_id",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "enabled", sa.Boolean(), nullable=False, server_default=sa.text("true"),
        ),
        sa.Column("sync_cursor", sa.String(64), nullable=False, server_default=""),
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
        sa.CheckConstraint(_PROVIDER_CHECK, name="ck_project_ticket_source_provider"),
    )
    op.create_index(
        "ix_project_ticket_source_project_id",
        "project_ticket_source",
        ["project_id"],
    )
    op.create_index(
        "ix_project_ticket_source_enabled",
        "project_ticket_source",
        ["enabled"],
    )

    op.create_table(
        "ticket_record",
        sa.Column(
            "source_id",
            UUID(as_uuid=False),
            sa.ForeignKey("project_ticket_source.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("external_id", sa.String(255), primary_key=True, nullable=False),
        sa.Column("fingerprint", sa.String(255), nullable=False, server_default=""),
        sa.Column("subject", sa.String(512), nullable=False, server_default=""),
        sa.Column("updated_on", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "distill_status", sa.String(32), nullable=False, server_default="pending",
        ),
        sa.Column("distill_error", sa.Text(), nullable=False, server_default=""),
        sa.Column("knowledge_fqn", sa.String(512), nullable=False, server_default=""),
        sa.Column("graph_fqn", sa.String(512), nullable=False, server_default=""),
        sa.Column("last_distilled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_ticket_record_source_id", "ticket_record", ["source_id"],
    )

    op.create_table(
        "ticket_ingest_run",
        sa.Column("id", UUID(as_uuid=False), primary_key=True, nullable=False),
        sa.Column(
            "source_id",
            UUID(as_uuid=False),
            sa.ForeignKey("project_ticket_source.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("external_id", sa.String(255), nullable=False, server_default=""),
        sa.Column("ticket_subject", sa.String(512), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("entries_written", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_ticket_ingest_run_source_id", "ticket_ingest_run", ["source_id"],
    )
    op.create_index(
        "ix_ticket_ingest_run_started_at", "ticket_ingest_run", ["started_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_ticket_ingest_run_started_at", "ticket_ingest_run")
    op.drop_index("ix_ticket_ingest_run_source_id", "ticket_ingest_run")
    op.drop_table("ticket_ingest_run")
    op.drop_index("ix_ticket_record_source_id", "ticket_record")
    op.drop_table("ticket_record")
    op.drop_index("ix_project_ticket_source_enabled", "project_ticket_source")
    op.drop_index("ix_project_ticket_source_project_id", "project_ticket_source")
    op.drop_table("project_ticket_source")
    op.drop_table("ticket_credential")
