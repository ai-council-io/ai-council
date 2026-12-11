"""Replace the cursor-driven access aggregate with a per-day reconciled one (AF-15/16).

Migration 009 stored one lifetime counter per entry and advanced a watermark over
`mcp_tool_call.id`. The audit found the watermark broken: eligibility was decided on
`started_at`, stamped when a tool STARTS, while the cursor moved on `id`, assigned when
the row is INSERTED — after the tool ENDS plus up to two seconds of dispatcher
batching. A row whose `started_at` was still inside the settle window while a higher id
had already left it was stepped over, and nothing could ever bring it back.

Measured on the reference stand before this migration: 175 inversions of the two axes
among 31 218 rows, 81 of them delivering knowledge, longest lag 39 s, and a single tool
call of 62 851 ms — already older than the 60 s window at the moment it lands.

## Why a new grain rather than a wider window

A lifetime counter cannot be PARTIALLY frozen. It has no way to say "this part of me is
still recomputable from raw events, that part is not", which is precisely why it needed
a cursor. A day can, so days are simply recomputed from whatever raw rows still exist and
a day whose rows are gone keeps what it was last given. Re-running becomes a no-op by
construction — the model `search_quality_daily` (013) already runs on, whose own comment
names AF-15/AF-16 as the defects it avoids. See ADR-066.

## Why the old rows are not carried across wholesale

They are rebuilt from raw instead, and the residue — what raw can no longer account for —
is captured here as `carryover` rows before the old table is dropped, in this same
transaction. On an install whose raw events still cover the aggregate's whole history the
residue is empty and nothing is written; on one that has lost partitions it is exactly
the unrecoverable part. Carrying the legacy total wholesale would double-count everything
the rebuild reproduces.

Negative residues are expected and clamped: the rebuild legitimately RECOVERS reads the
old cursor had stepped over.

## Operational rule for whoever writes the next data migration

`knowledge_access_day` fingerprints a day as `(row count, sum of ids)` per source. That
is blind to an in-place UPDATE of the delivery columns — and migration 010 was exactly
such a rewrite. **Any migration that rewrites `mcp_tool_call.delivered_knowledge` or a
`client_hook_event` delivery payload in place must also `DELETE FROM
knowledge_access_day`**, or the affected days will never be recomputed.

Revision ID: 014
Revises: 013
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "014"
down_revision = "013"
branch_labels = None
depends_on = None


#: Deliveries raw events can still account for, per entry, deduplicated per event
#: exactly as the reconcile does it. Both sources, because the aggregate counted both.
#:
#: Grouped by `fqn` ALONE, deliberately. The legacy row carries whichever tenant
#: happened to be seen first (`merge_into_existing` pinned it and never revised it),
#: so joining on the company would compare a legacy total against one tenant's share
#: of the rebuild and invent a residue for every entry two companies had read.
_REBUILDABLE = """
SELECT fqn, count(*) AS rebuildable
FROM (
    -- The source tag keeps the two id spaces apart: both tables number from their
    -- own sequence, so a bare (id, fqn) pair could collide across them.
    SELECT DISTINCT 'tool' AS src, id, fqn
    FROM (
        SELECT id, jsonb_array_elements_text(delivered_knowledge) AS fqn
        FROM mcp_tool_call
        WHERE jsonb_typeof(delivered_knowledge) = 'array'
          AND delivered_knowledge <> '[]'::jsonb
    ) t
    UNION ALL
    SELECT DISTINCT 'hook' AS src, id, fqn
    FROM (
        SELECT id, unnest(string_to_array(payload ->> 'delivered', ',')) AS fqn
        FROM client_hook_event
        WHERE event_type = 'knowledge_delivered'
          AND payload ->> 'delivered' IS NOT NULL
    ) h
    WHERE fqn <> ''
) d
GROUP BY fqn
"""


def upgrade() -> None:
    op.create_table(
        "knowledge_access_daily",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("company_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("fqn", sa.Text, nullable=False),
        # One column per delivery channel. The cursor version added them together
        # before writing, so "does the Read hook deliver more knowledge than the tools"
        # had no answer in the data.
        sa.Column("tool_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("hook_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "carryover", sa.Boolean, nullable=False, server_default=sa.text("false"),
        ),
    )
    # What actually makes "one row per day, tenant and entry" true. NULLS NOT DISTINCT
    # (PostgreSQL 15+) because rows predating tenancy stamping carry a NULL company and
    # would otherwise be mutually distinct, letting a second pass double them.
    #
    # `carryover` is part of the key, not just of the DELETE predicate the reconcile
    # uses. The residue is dated to the entry's last read, which is very often a day
    # the reconcile also writes, so without it the two collide — and making the
    # exemption structural means a future rewrite of that predicate cannot quietly
    # merge the one thing raw events can never rebuild back into the rebuildable half.
    op.create_index(
        "uq_knowledge_access_daily",
        "knowledge_access_daily",
        ["day", "company_id", "fqn", "carryover"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    # The read is "this tenant, this project's entries" and the project filter is a
    # prefix match on `fqn`. A plain btree cannot serve LIKE 'pid::%' unless the
    # database was initdb'd with the C collation, and the official image is en_US.utf8.
    op.create_index(
        "ix_knowledge_access_daily_company_fqn",
        "knowledge_access_daily",
        ["company_id", sa.text("fqn text_pattern_ops")],
    )
    op.create_index(
        "ix_knowledge_access_daily_day", "knowledge_access_daily", ["day"],
    )

    op.create_table(
        "knowledge_access_day",
        sa.Column("day", sa.Date, primary_key=True),
        sa.Column("tool_rows", sa.Integer, nullable=False, server_default="0"),
        sa.Column("tool_id_sum", sa.Numeric(38, 0), nullable=False, server_default="0"),
        sa.Column("hook_rows", sa.Integer, nullable=False, server_default="0"),
        sa.Column("hook_id_sum", sa.Numeric(38, 0), nullable=False, server_default="0"),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
    )

    # Capture the residue BEFORE dropping the source of truth for it, in this
    # transaction, so "verify, then drop" is a property of the migration rather than a
    # manual step somebody has to remember to run first.
    op.execute(
        f"""
        INSERT INTO knowledge_access_daily
            (day, company_id, fqn, tool_count, hook_count, last_at, carryover)
        SELECT (k.last_at AT TIME ZONE 'UTC')::date,
               k.company_id,
               k.fqn,
               (k.access_count - coalesce(r.rebuildable, 0))::int,
               0,
               k.last_at,
               true
        FROM knowledge_access k
        LEFT JOIN ({_REBUILDABLE}) r ON r.fqn = k.fqn
        WHERE k.access_count - coalesce(r.rebuildable, 0) > 0
        """,  # noqa: S608 — no user input; _REBUILDABLE is a module constant
    )

    op.drop_index("ix_knowledge_access_company_last", table_name="knowledge_access")
    op.drop_table("knowledge_access")
    op.drop_table("knowledge_access_state")


def downgrade() -> None:
    # 009's downgrade drops both of these, so they must exist again or the chain
    # 014 -> 013 -> ... -> 009 raises. Empty: the aggregate is rebuilt from raw events
    # by the first rollup pass, which is the entire point of the new shape.
    op.create_table(
        "knowledge_access",
        sa.Column("fqn", sa.Text, primary_key=True),
        sa.Column("company_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("access_count", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recent_at", postgresql.JSONB(), nullable=True),
    )
    op.create_index(
        "ix_knowledge_access_company_last",
        "knowledge_access",
        ["company_id", "last_at"],
    )
    op.create_table(
        "knowledge_access_state",
        sa.Column("id", sa.SmallInteger, primary_key=True),
        sa.Column("last_event_id", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column(
            "last_hook_event_id", sa.BigInteger, nullable=False, server_default="0",
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_knowledge_access_state_single_row"),
    )
    op.execute(
        "INSERT INTO knowledge_access_state (id, last_event_id, updated_at) "
        "VALUES (1, 0, now()) ON CONFLICT (id) DO NOTHING",
    )

    op.drop_index("ix_knowledge_access_daily_day", table_name="knowledge_access_daily")
    op.drop_index(
        "ix_knowledge_access_daily_company_fqn", table_name="knowledge_access_daily",
    )
    op.drop_index("uq_knowledge_access_daily", table_name="knowledge_access_daily")
    op.drop_table("knowledge_access_day")
    op.drop_table("knowledge_access_daily")
