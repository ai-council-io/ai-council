"""Add ``repositories`` table + backfill one repository per existing project.

ADR-046 (multi-repo projects): repository identity moves off the ``projects``
scalar columns into a 0..N child table. Every existing project gets exactly
one backfilled repository row derived from its legacy columns:

- ``name`` — filesystem-safe slug of the canonical URL's last segment
  (``local://`` rows fall back to the repository_url basename, then the
  project name); doubles as the clone directory name under the project root.
- ``local_path`` — for ``provider='local'`` rows, the legacy
  ``repository_url`` (the on-host filesystem path under the projects mount).
- ``last_polled_sha`` / ``last_batch_sha`` — watermarks move per-repo.

The legacy ``projects`` columns are intentionally KEPT and keep mirroring
the first repository until every reader migrates (dropped in M8.1).

``canonical_url`` stays globally UNIQUE (a repo cannot belong to two
projects); ``projects.canonical_url`` is already UNIQUE, so the backfill
cannot conflict.

Revision ID: 033
Revises: 032
Create Date: 2026-07-04
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from state_service.repo_slug import slugify_repo_name

revision: str = "033"
down_revision: str | None = "032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "repositories",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=False),
            primary_key=True,
        ),
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "provider",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'local'"),
        ),
        sa.Column("canonical_url", sa.String(length=1024), nullable=False),
        sa.Column("provider_repo_id", sa.String(length=255), nullable=True),
        sa.Column(
            "default_branch",
            sa.String(length=255),
            nullable=False,
            server_default=sa.text("'main'"),
        ),
        sa.Column("local_path", sa.String(length=1024), nullable=True),
        sa.Column("last_polled_sha", sa.String(length=64), nullable=True),
        sa.Column("last_batch_sha", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "provider IN ('gitlab', 'github', 'local')",
            name="ck_repositories_provider",
        ),
        sa.UniqueConstraint("canonical_url", name="uq_repositories_canonical_url"),
        sa.UniqueConstraint("project_id", "name", name="uq_repositories_project_name"),
    )
    op.create_index(
        "ix_repositories_project_id", "repositories", ["project_id"],
    )

    # Backfill: one repository per existing project, derived from the legacy
    # scalar columns. Runs row-by-row in Python (small table, one-shot) so the
    # name slug matches exactly what the AddRepository write path produces.
    bind = op.get_bind()
    projects = bind.execute(
        sa.text(
            "SELECT id, name, repository_url, default_branch, provider, "
            "provider_project_id, canonical_url, last_polled_sha, last_batch_sha "
            "FROM projects",
        ),
    ).mappings().all()
    insert = sa.text(
        "INSERT INTO repositories (id, project_id, name, description, provider, "
        "canonical_url, provider_repo_id, default_branch, local_path, "
        "last_polled_sha, last_batch_sha) "
        "VALUES (:id, :project_id, :name, '', :provider, :canonical_url, "
        ":provider_repo_id, :default_branch, :local_path, :last_polled_sha, "
        ":last_batch_sha)",
    )
    for p in projects:
        is_local = (p["provider"] or "local") == "local"
        raw = p["canonical_url"] or ""
        # local:// canonical URLs carry no name — prefer the on-host path
        # basename, then the human project name.
        fallback = slugify_repo_name(
            p["repository_url"] or "", fallback=p["name"] or "",
        ) if is_local else (p["name"] or "")
        bind.execute(
            insert,
            {
                "id": str(uuid4()),
                "project_id": p["id"],
                "name": slugify_repo_name(raw, fallback=fallback),
                "provider": p["provider"] or "local",
                "canonical_url": p["canonical_url"],
                "provider_repo_id": p["provider_project_id"],
                "default_branch": p["default_branch"] or "main",
                "local_path": (p["repository_url"] or None) if is_local else None,
                "last_polled_sha": p["last_polled_sha"],
                "last_batch_sha": p["last_batch_sha"],
            },
        )


def downgrade() -> None:
    # Backfilled rows are derived data (legacy columns still hold the same
    # identity), so dropping the table loses nothing irrecoverable.
    op.drop_index("ix_repositories_project_id", table_name="repositories")
    op.drop_table("repositories")
