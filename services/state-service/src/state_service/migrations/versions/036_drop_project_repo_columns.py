"""Drop the legacy repo-identity columns from ``projects`` (ADR-046, M8.1.b).

The repository set (``repositories`` table, migration 033) is the only
source of repo identity now; the wire-level legacy fields are derived
from the first repository at proto-conversion time. The dropped columns
were a first-repo mirror maintained during the M1–M7 transition.

Downgrade recreates the columns (nullable / defaulted) and backfills them
from each project's first repository so a rollback stays functional.

Revision ID: 036
Revises: 035
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "036"
down_revision = "035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("uq_projects_canonical_url", "projects", type_="unique")
    op.drop_constraint("ck_projects_provider", "projects", type_="check")
    for column in (
        "repository_url",
        "default_branch",
        "provider",
        "provider_project_id",
        "canonical_url",
        "last_polled_sha",
    ):
        op.drop_column("projects", column)


def downgrade() -> None:
    op.add_column("projects", sa.Column("repository_url", sa.String(1024), nullable=True))
    op.add_column("projects", sa.Column(
        "default_branch", sa.String(255), nullable=False,
        server_default=sa.text("'main'"),
    ))
    op.add_column("projects", sa.Column(
        "provider", sa.String(32), nullable=False,
        server_default=sa.text("'local'"),
    ))
    op.add_column("projects", sa.Column("provider_project_id", sa.String(255), nullable=True))
    op.add_column("projects", sa.Column("canonical_url", sa.String(1024), nullable=True))
    op.add_column("projects", sa.Column("last_polled_sha", sa.String(64), nullable=True))
    # Backfill from the first repository (creation order) so rolled-back
    # readers see a coherent mirror again.
    op.execute(
        """
        UPDATE projects p SET
            provider = COALESCE(r.provider, 'local'),
            canonical_url = COALESCE(
                NULLIF(r.canonical_url, ''), 'local://' || p.id
            ),
            provider_project_id = r.provider_repo_id,
            default_branch = COALESCE(r.default_branch, 'main'),
            repository_url = CASE
                WHEN COALESCE(r.provider, 'local') = 'local'
                    THEN r.local_path
                ELSE r.canonical_url
            END,
            last_polled_sha = r.last_polled_sha
        FROM (
            SELECT DISTINCT ON (project_id) *
            FROM repositories ORDER BY project_id, created_at ASC, id ASC
        ) r
        WHERE r.project_id = p.id
        """
    )
    op.execute(
        "UPDATE projects SET canonical_url = 'local://' || id "
        "WHERE canonical_url IS NULL"
    )
    op.alter_column("projects", "canonical_url", nullable=False)
    op.create_unique_constraint(
        "uq_projects_canonical_url", "projects", ["canonical_url"],
    )
    op.create_check_constraint(
        "ck_projects_provider", "projects",
        "provider IN ('gitlab', 'github', 'local')",
    )
