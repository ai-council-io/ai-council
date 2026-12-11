"""Add forge-identity columns to projects.

T2.1 of the workspace roadmap, `knowledge/note/22e46db9d2f748d8b6475262d79d8eba`
(ADR-024, ADR-025). Projects become identified by
their canonical forge URL instead of a local filesystem path. Legacy rows get
``provider='local'`` and a synthesised ``local://<id>`` canonical URL so that
existing analysis data remains reachable during the transition described in
roadmap §2.3 (read-only local projects + ``council-cli import-local-project``
later migrates them onto real forge identities).

Columns added:

* ``provider`` VARCHAR(32) NOT NULL DEFAULT 'local' with a CHECK constraint
  restricting values to ('gitlab', 'github', 'local'). Plain VARCHAR + CHECK
  is used rather than a Postgres ENUM — same rationale as migration 007
  (evolvability, DML diff-ability).
* ``canonical_url`` VARCHAR(1024) NOT NULL UNIQUE. Identity key for forge
  repos; the same repo connected by two users resolves to the same row.
* ``provider_project_id`` VARCHAR(255) nullable — forge-internal numeric
  (GitLab) or ``owner/name`` (GitHub) id; null for ``provider='local'``.

``default_branch`` already exists on the table (``String(255)`` with default
``'main'``) and is reused as-is — no migration work needed.

The UNIQUE constraint is added AFTER backfill so existing rows can be
populated in place; for legacy data we use ``local://<project_id>`` which is
guaranteed unique (UUID-based) and deterministic, even if two legacy rows
pointed at the same ``repository_url``.

Revision ID: 008
Revises: 007
Create Date: 2026-04-23

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "008"
down_revision: str | None = "007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_PROVIDER_CHECK = "provider IN ('gitlab', 'github', 'local')"


def upgrade() -> None:
    # Provider: add nullable first so existing rows are accepted, then backfill
    # to 'local', then tighten to NOT NULL + DEFAULT + CHECK.
    op.add_column(
        "projects",
        sa.Column("provider", sa.String(32), nullable=True),
    )
    op.execute("UPDATE projects SET provider = 'local' WHERE provider IS NULL")
    op.alter_column(
        "projects",
        "provider",
        nullable=False,
        server_default=sa.text("'local'"),
    )
    op.create_check_constraint(
        "ck_projects_provider",
        "projects",
        _PROVIDER_CHECK,
    )

    # provider_project_id: nullable throughout (null for provider='local').
    op.add_column(
        "projects",
        sa.Column("provider_project_id", sa.String(255), nullable=True),
    )

    # canonical_url: add nullable, backfill 'local://<id>' for legacy rows,
    # then tighten to NOT NULL and add UNIQUE.
    op.add_column(
        "projects",
        sa.Column("canonical_url", sa.String(1024), nullable=True),
    )
    op.execute(
        """
        UPDATE projects
           SET canonical_url = 'local://' || id
         WHERE canonical_url IS NULL
        """,
    )
    op.alter_column(
        "projects",
        "canonical_url",
        nullable=False,
    )
    op.create_unique_constraint(
        "uq_projects_canonical_url",
        "projects",
        ["canonical_url"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_projects_canonical_url", "projects", type_="unique")
    op.drop_column("projects", "canonical_url")
    op.drop_column("projects", "provider_project_id")
    op.drop_constraint("ck_projects_provider", "projects", type_="check")
    op.drop_column("projects", "provider")
