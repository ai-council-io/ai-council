"""``hook_machines`` names the build of the hook program that computed each report (HK-7.50).

"Codex: 4 of 8 of Council's functions work" is a number the installed hook program computed. The
person reads it to decide whether to run the installer again, so the row has to say which build
produced it — the one the loader prepared, or an older one the checkout has moved past. An install
from an archive has no checkout, and its ``working_copy`` is empty.

Every column carries an empty default so a row written by an install older than this field reads
without a backfill: "unknown", not "false".

Revision ID: 087
Revises: 086
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "087"
down_revision: str | None = "086"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "hook_machines",
        sa.Column("built_at", sa.String(64), nullable=False, server_default=""),
    )
    op.add_column(
        "hook_machines",
        sa.Column("working_copy", sa.String(64), nullable=False, server_default=""),
    )
    op.add_column(
        "hook_machines",
        sa.Column("program_stale", sa.Boolean(), nullable=False, server_default="false"),
    )


def downgrade() -> None:
    op.drop_column("hook_machines", "program_stale")
    op.drop_column("hook_machines", "working_copy")
    op.drop_column("hook_machines", "built_at")
