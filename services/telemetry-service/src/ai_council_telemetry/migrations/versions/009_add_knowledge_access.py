"""Add ``knowledge_access`` + its rollup watermark (AM-2.3.a).

`mcp_tool_call` is month-partitioned, and once retention starts dropping old
partitions the answer to "how often has this entry been read" disappears with
them. AM-3.1's retention score reads back months, so computed from raw events
alone it would begin lying the moment the first partition went — calling an entry
dead that had been read all year.

Per roadmap §0.1.1 this table holds ONLY what cannot be recomputed: a count, a
last-seen time, a bounded window of recent timestamps. Type, bindings and
`linked_count` stay in the graph. That is what separates this from
`agent_session.edited_files`, which was deleted in 004 precisely because it
mirrored a source that stays alive.

Deliberately NOT partitioned: it is the thing that has to outlive partitioning.

`fqn` carries the AM-2.2 safe identifier — no path, no branch, no title.

Revision ID: 009
Revises: 008
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "009"
down_revision = "008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_access",
        sa.Column("fqn", sa.Text, primary_key=True),
        # The read path filters by tenant (ADR-041 phase 7.4); the project→company
        # mapping lives in another service's database and cannot be joined here.
        sa.Column("company_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("access_count", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recent_at", postgresql.JSONB(), nullable=True),
    )
    # "What was read recently, per tenant" is the query this exists to answer.
    op.create_index(
        "ix_knowledge_access_company_last",
        "knowledge_access",
        ["company_id", "last_at"],
    )

    op.create_table(
        "knowledge_access_state",
        sa.Column("id", sa.SmallInteger, primary_key=True),
        sa.Column("last_event_id", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_knowledge_access_state_single_row"),
    )
    op.execute(
        "INSERT INTO knowledge_access_state (id, last_event_id, updated_at) "
        "VALUES (1, 0, now()) ON CONFLICT (id) DO NOTHING",
    )


def downgrade() -> None:
    op.drop_index("ix_knowledge_access_company_last", table_name="knowledge_access")
    op.drop_table("knowledge_access_state")
    op.drop_table("knowledge_access")
