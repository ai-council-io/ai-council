"""Add ``delivered_knowledge`` to ``mcp_tool_call`` (AM-2.2).

Which knowledge/convention entries a call actually handed over, each recorded as
``<pid>::<kind>/<type>/h<digest>``: project and type readable, tail hashed. A
code-entity FQN and a branch name never appear here in any form — see
``ai_council_shared.telemetry.identifiers`` for why both are refused rather than
hashed.

This is the source AM-2.3 rolls up into ``knowledge_access``, which exists because
this table is month-partitioned and retention deletes the evidence.

Nullable, like 007: a row written before the column existed genuinely recorded no
deliveries, and NULL says that where ``[]`` would claim "checked, delivered
nothing".

``mcp_tool_call`` is month-partitioned; ``ADD COLUMN`` on the parent cascades.

Revision ID: 008
Revises: 007
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mcp_tool_call",
        sa.Column("delivered_knowledge", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("mcp_tool_call", "delivered_knowledge")
