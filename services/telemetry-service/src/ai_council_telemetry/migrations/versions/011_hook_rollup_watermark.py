"""Second watermark, for the hook delivery source (AM-2.3.c).

The rollup now folds two tables: `mcp_tool_call` (tool deliveries) and
`client_hook_event` (context handed to the Read hook, the larger channel in normal
work). Their `id` sequences are independent, so one watermark cannot track both —
sharing it would either skip whole ranges of one table or re-read them forever.

Nullable-free with a 0 default: 0 means "nothing folded yet", which is exactly true
on the row created by 009 before this source existed.

Revision ID: 011
Revises: 010
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "011"
down_revision = "010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "knowledge_access_state",
        sa.Column(
            "last_hook_event_id", sa.BigInteger, nullable=False, server_default="0",
        ),
    )


def downgrade() -> None:
    op.drop_column("knowledge_access_state", "last_hook_event_id")
