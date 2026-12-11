"""document_source_file (fingerprint watermark) + document_ingest_run (journal)

Revision ID: 041
Revises: 040
Create Date: 2026-07-15

ADR-055. ``document_source_file`` is the per-document ``last_polled_sha``
equivalent (content fingerprint + ingest status); ``document_ingest_run`` is the
append-only ingest journal surfaced in the UI.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "041"
down_revision: str | None = "040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_source_file",
        sa.Column(
            "source_id",
            UUID(as_uuid=False),
            sa.ForeignKey("project_document_source.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("file_id", sa.String(255), primary_key=True, nullable=False),
        sa.Column("fingerprint", sa.String(255), nullable=False, server_default=""),
        sa.Column("mime_type", sa.String(255), nullable=False, server_default=""),
        sa.Column("name", sa.String(512), nullable=False, server_default=""),
        sa.Column("modified_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "ingest_status", sa.String(32), nullable=False, server_default="pending",
        ),
        sa.Column("ingest_error", sa.Text(), nullable=False, server_default=""),
        sa.Column("last_ingested_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_document_source_file_source_id", "document_source_file", ["source_id"],
    )

    op.create_table(
        "document_ingest_run",
        sa.Column("id", UUID(as_uuid=False), primary_key=True, nullable=False),
        sa.Column(
            "source_id",
            UUID(as_uuid=False),
            sa.ForeignKey("project_document_source.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("file_id", sa.String(255), nullable=False, server_default=""),
        sa.Column("file_name", sa.String(512), nullable=False, server_default=""),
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
        "ix_document_ingest_run_source_id", "document_ingest_run", ["source_id"],
    )
    op.create_index(
        "ix_document_ingest_run_started_at", "document_ingest_run", ["started_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_document_ingest_run_started_at", "document_ingest_run")
    op.drop_index("ix_document_ingest_run_source_id", "document_ingest_run")
    op.drop_table("document_ingest_run")
    op.drop_index("ix_document_source_file_source_id", "document_source_file")
    op.drop_table("document_source_file")
