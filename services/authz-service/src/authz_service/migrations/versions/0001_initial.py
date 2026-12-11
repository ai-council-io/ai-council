"""initial baseline (empty schema)

Revision ID: 0001
Revises:
Create Date: 2026-06-23

Establishes the Alembic version baseline for ``ai_council_authz``. No tables
yet — ``companies`` / ``company_members`` land in phase 1.1, ``roles`` /
``user_roles`` / ``permissions`` in phase 2.1.
"""

from __future__ import annotations

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Intentionally empty: this revision creates no schema. It exists so
    # ``alembic_version`` has a row on a fresh ``ai_council_authz``, which is
    # what lets 0002+ run as ordinary upgrades instead of each having to cope
    # with an unstamped database. Adding DDL here would rewrite history for
    # every deployment already stamped at 0001 — put it in a new revision.
    pass


def downgrade() -> None:
    # Intentionally empty: the mirror of ``upgrade``. There is nothing to undo,
    # and downgrading to the baseline must leave the database at "empty schema,
    # stamped", not drop the version table.
    pass
