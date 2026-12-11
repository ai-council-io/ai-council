"""How far a branch sweep got when it could not get all the way.

Before this, a sweep either wrote everything or was killed by its activity budget reporting
NOTHING — and on the largest repository in production (huge-crm, 2 590 branches) it was the second,
every hour for three weeks. From outside, "this project is too large for one pass and is making
progress" and "this project fails every hour" looked identical: both left no row worth reading.

``branches_pending`` is what the inference did not reach before its share of the budget ran
out. Its repository is deliberately NOT written that pass: a map missing parents would
overwrite real ones with nothing, and those branches would read the default branch's knowledge
instead of their own line's. What WAS inferred is cached (ADR-106), so the next pass starts
from it — which is what turns "never" into "in a few passes".

``converged`` is the whole project's answer: every repository inferred and written. Neither
field is an error, and neither belongs in ``errors``: a pass that did two thirds of a large
repository succeeded at two thirds of a large repository.

No backfill. A row written before this change never measured either number; ``0`` and ``true``
are what the defaults say, not a claim that those passes converged.

Revision ID: 062
Revises: 061
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "062"
down_revision = "061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "branch_sync_run",
        sa.Column("branches_pending", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "branch_sync_run",
        sa.Column(
            "converged", sa.Boolean(), nullable=False, server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    op.drop_column("branch_sync_run", "converged")
    op.drop_column("branch_sync_run", "branches_pending")
