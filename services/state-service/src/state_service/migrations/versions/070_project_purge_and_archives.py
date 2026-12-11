"""A project's deletion is a tracked operation, and what people wrote about it is kept (ADR-180).

Three things, all for one reason: deleting or clearing a project used to be one HTTP call that
ran every step inline, gave up at the first timeout, and — when the graph refused — deleted the
project row anyway and answered 204. On 2026-09-28 that left 78 204 of a deleted project's 123 204
nodes behind with no row to own them, and the stand already held 1.58 million such nodes of 18
deleted projects.

* ``projects.purge_*`` — the purge in progress. A project being deleted stays a row until the
  last step: that row is how every reader can tell it is going away, and how a failed step is
  shown to a person and retried. ``purge_kind`` is NULL while nothing is asked for.
* ``projects.last_clear`` — what the last finished clear deleted and kept, as the stores counted
  it. A clear runs in the background now; without this the person who asked would never see
  that their knowledge was kept. NULL means never cleared — not a clear that removed nothing.
* ``project_archives`` — the knowledge and conventions of a deleted project, as the export bundle
  (ADR-023). No foreign key: the project it names is deleted right after, or never had a row (an
  orphan). A deletion that cannot archive stops before it deletes anything.
* ``orphan_sweep`` — the last look of the sweep that finds graph data whose project is gone. One
  row: it is a snapshot, like the MR sweep's (ADR-147), not a history.

The downgrade drops all three. An archive is a copy of an export anyone could have downloaded;
dropping it loses a copy, and the downgrade runs code that has no reader for it.

Revision ID: 070
Revises: 069
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "070"
down_revision: str | None = "069"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("purge_kind", sa.String(length=16), nullable=True))
    op.add_column(
        "projects", sa.Column("purge_requested_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Text, not a UUID: it is the audit of who asked, and a system caller has no user id.
    op.add_column("projects", sa.Column("purge_requested_by", sa.String(length=255), nullable=True))
    op.add_column("projects", sa.Column("purge_error", sa.Text(), nullable=True))
    op.add_column("projects", sa.Column("last_clear", postgresql.JSONB(), nullable=True))
    op.create_check_constraint(
        "ck_projects_purge_kind",
        "projects",
        "purge_kind IS NULL OR purge_kind IN ('delete', 'clear')",
    )
    # A purge without its moment is a claim nobody can age.
    op.create_check_constraint(
        "ck_projects_purge_requested_at",
        "projects",
        "(purge_kind IS NULL) = (purge_requested_at IS NULL)",
    )

    op.create_table(
        "project_archives",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("project_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("project_name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("company_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("archived_by", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("reason", sa.String(length=16), nullable=False),
        sa.Column(
            "archived_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("bundle", sa.LargeBinary(), nullable=False),
        sa.Column("bundle_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("knowledge_entries", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("conventions", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("reason IN ('delete', 'orphan')", name="ck_project_archives_reason"),
    )
    op.create_index(
        "ix_project_archives_company_archived",
        "project_archives",
        ["company_id", sa.text("archived_at DESC")],
    )

    op.create_table(
        "orphan_sweep",
        # One row, always id 1: the sweep's last look replaces the one before.
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("swept_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failure", sa.Text(), nullable=False, server_default=""),
        sa.Column("scopes_seen", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("live_projects", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "orphans", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb"),
        ),
        sa.CheckConstraint("id = 1", name="ck_orphan_sweep_single_row"),
    )


def downgrade() -> None:
    op.drop_table("orphan_sweep")
    op.drop_index("ix_project_archives_company_archived", table_name="project_archives")
    op.drop_table("project_archives")
    op.drop_constraint("ck_projects_purge_requested_at", "projects", type_="check")
    op.drop_constraint("ck_projects_purge_kind", "projects", type_="check")
    op.drop_column("projects", "last_clear")
    op.drop_column("projects", "purge_error")
    op.drop_column("projects", "purge_requested_by")
    op.drop_column("projects", "purge_requested_at")
    op.drop_column("projects", "purge_kind")
