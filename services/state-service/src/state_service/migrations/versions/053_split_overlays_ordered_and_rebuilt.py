"""Split branch_sync_run.overlays_recomputed into ordered and rebuilt (audit AF-256).

The column counted what a pass ORDERED — the size of the stale set — and was named, commented
and rendered as what it rebuilt. A failed rebuild lands in ``errors`` and is deliberately not
subtracted (hiding it would make a broken pass look like a small one), so the number was right
for the question it answered and wrong for the one its name asked.

Existing rows keep their value under the honest name, and ``overlays_rebuilt`` starts at 0 for
them — NOT equal to ordered. Backfilling it from the old column would assert that every past
pass finished everything it started, which is the very claim this split exists to stop making.

Revision ID: 053
Revises: 052
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "053"
down_revision = "052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "branch_sync_run",
        "overlays_recomputed",
        new_column_name="overlays_ordered",
    )
    op.add_column(
        "branch_sync_run",
        sa.Column(
            "overlays_rebuilt",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )


def downgrade() -> None:
    op.drop_column("branch_sync_run", "overlays_rebuilt")
    op.alter_column(
        "branch_sync_run",
        "overlays_ordered",
        new_column_name="overlays_recomputed",
    )
