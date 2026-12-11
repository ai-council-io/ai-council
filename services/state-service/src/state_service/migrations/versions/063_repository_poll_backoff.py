"""A repository the forge refuses is asked less and less often, and says why it is quiet.

Measured on production 2026-09-14: project ab000000's repository ``big-crm`` had been deleted
or renamed on its forge, and the commit-poll sweep produced 288 warnings a day against
it — the 289th attempt having exactly as much reason to succeed as the second. The same 404
came back from ``sync_branches._merges_from_forge`` and from the ticket-source sweep.

Swallowing the refusal is deliberate and stays (one dead repository must not pause the sweep
for every other project). What these columns add is that the swallow now leaves a trace:

``poll_consecutive_failures`` — how many attempts in a row the forge refused. Reset to 0 by
any successful poll, including one that finds no new commits: the question the counter
answers is "can we reach it", not "did anything change".

``poll_next_at`` — when the sweep may ask again. NULL means now, which is what every existing
row gets and what a success writes. The delay is computed from the counter by
``state_service.poll_backoff``.

``poll_last_error`` — the forge's own words, for the project's repository settings. Without
it the only surface naming the cause is an orchestrator log line no operator has.

No backfill and no index. Every existing row reads as "never failed, due now", which is true
of a healthy repository and costs one wasted attempt on a broken one — after which it is
carrying its own state. The table is small (one row per repository of a project) and the
sweep already reads all of it.

Revision ID: 063
Revises: 062
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "063"
down_revision = "062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "repositories",
        sa.Column(
            "poll_consecutive_failures",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "repositories",
        sa.Column("poll_next_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "repositories",
        sa.Column("poll_last_error", sa.Text(), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("repositories", "poll_last_error")
    op.drop_column("repositories", "poll_next_at")
    op.drop_column("repositories", "poll_consecutive_failures")
