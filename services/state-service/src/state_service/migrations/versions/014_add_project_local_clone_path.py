"""Add ``projects.local_clone_path`` for Council-side clone of forge projects (T2.5.a, ADR-024).

The upcoming ``clone_or_pull_repo`` orchestrator activity (T2.5.c) clones a
forge-based project locally on the Council host so parser-service has a
filesystem path to walk. The clone path needs to survive workflow rotations
and process restarts, so it lives alongside the project row.

Semantics:

* ``NULL`` for every existing row at upgrade time — no project has been
  cloned yet by the new pipeline. Pre-T2.5 ``provider='local'`` projects
  continue to use ``repository_url`` as the on-host filesystem path; the
  orchestrator's path-resolution helper picks ``local_clone_path`` when set
  and falls back to ``repository_url`` otherwise (see ``_project_to_proto``
  in servicer).
* non-NULL — absolute filesystem path on the Council host where the most
  recent clone of the project's main branch lives, e.g.
  ``/clones/<project_id>``. T2.5.c writes here after a successful clone.

No CHECK constraint couples ``provider`` and the column: a future ops
workflow may decide to populate ``local_clone_path`` for legacy ``local``
projects too (effectively migrating them off ``repository_url``-as-path),
and a coupling here would block that without value.

Width 1024 mirrors ``repository_url`` and ``mr_web_url`` — long enough for
deeply-nested path prefixes on shared volumes.

Revision ID: 014
Revises: 013
Create Date: 2026-04-26

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "014"
down_revision: str | None = "013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column("local_clone_path", sa.String(1024), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("projects", "local_clone_path")
