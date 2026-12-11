"""Drop ``budget_usd_cap`` from every task's ``backend_config``: the product keeps no prices.

A task's budget is caps per kind of token, ``backend_config.token_caps`` (owner decision 2026-10-28,
`knowledge/decision/504bfc4e910c410599ed3b153eea3795`). The dollar cap is read by nobody since, and
there is nothing to translate it into. Left in place it reads, to anyone opening the config, as a
limit the task does not have. Only the key goes; every other setting of the task stays, and a task
without the key is not rewritten.

The downgrade does not put anything back: a value nothing reads has no state to restore.

Revision ID: 082
Revises: 081
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "082"
down_revision: str | None = "081"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE task SET backend_config = backend_config - 'budget_usd_cap'"
            " WHERE backend_config ? 'budget_usd_cap'",
        ),
    )


def downgrade() -> None:
    """Nothing to restore — see the module docstring."""
