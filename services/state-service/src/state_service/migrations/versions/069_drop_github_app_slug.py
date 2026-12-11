"""Drop the stored GitHub App slug: GitHub names it itself.

forge-service reads the App's slug and page from ``GET /app`` (signed with the App ID and private
key), so ``forge.github.app_slug`` is read by nobody. The row is removed rather than left behind
because the key was classified non-secret — its value was shown on Settings → Git Forges in clear —
and on 2026-09-28 the value stored there was the App's client secret: GitHub's App page shows no
field called "slug", and the one the admin reached for was the wrong one.

The downgrade does not put anything back: a value nothing reads has no state to restore, and the
older code it would serve asked for the slug on the settings page again.

Revision ID: 069
Revises: 068
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "069"
down_revision: str | None = "068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        sa.text("DELETE FROM system_config WHERE key = :key").bindparams(
            key="forge.github.app_slug",
        ),
    )


def downgrade() -> None:
    """Nothing to restore — see the module docstring."""
