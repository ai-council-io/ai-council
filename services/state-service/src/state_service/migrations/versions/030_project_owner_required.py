"""Make ``projects.owner_id`` mandatory (backfill legacy NULLs, then NOT NULL).

ADR-041. Every project must have an owner (the creating user) — the owner drives
the project-owner authorization bypass; an ownerless project is unreachable via
that bypass. Going forward the ``create_project`` chokepoint rejects an empty
``owner_id`` (and the api-gateway fails closed without an authenticated user), so
NULL owners cannot be created. This migration cleans up legacy NULL rows:
backfills them to the seed platform admin (resolved dynamically — all such rows
live in the default company, of which admin is a member), then tightens the
column to NOT NULL. Mirrors migration 008's backfill→NOT-NULL pattern.

Revision ID: 030
Revises: 029
Create Date: 2026-06-24
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "030"
down_revision: str | None = "029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Backfill legacy ownerless projects to the earliest platform admin. On a
    # fresh DB (no projects) this updates 0 rows; the NOT NULL alter then
    # succeeds on the empty table.
    op.execute(
        "UPDATE projects SET owner_id = ("
        "  SELECT id FROM users WHERE role = 'admin' ORDER BY created_at ASC LIMIT 1"
        ") WHERE owner_id IS NULL",
    )
    op.alter_column("projects", "owner_id", nullable=False)


def downgrade() -> None:
    # Relax the constraint; previously-NULL rows are not restored (the backfill
    # is intentionally irreversible).
    op.alter_column("projects", "owner_id", nullable=True)
