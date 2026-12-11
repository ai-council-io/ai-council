"""Add the daily search-quality aggregate behind the follow-up metric (AM-4.1 / AF-5).

`mcp_tool_call` is month-partitioned, so the follow-up rate computed from raw events
alone stops being answerable the moment the first partition is dropped. Same reasoning
as `knowledge_access` in 009, and the same rule from roadmap §0.1.1: store only what
cannot be recomputed.

Both tables are deliberately NOT partitioned — they are the thing that outlives
partitioning.

## Why the denominator gets a table of its own

`search_followup_daily` alone would be a numerator whose denominator dies on a
different schedule. Once the raw partition behind a day is gone, "12 follow-ups" is
unreadable: twelve out of twenty is alarming, twelve out of nine hundred is noise. So
the eligible-search count is stored beside it, for the same days, by the same pass.

`unmeasurable_searches` is the third number and not an afterthought: a call whose
`result_fingerprint` is absent cannot be judged empty or useful, so it enters neither
half of the rate. Without it a reader cannot tell a quiet metric from a blind one —
which is exactly how this metric spent its first two days reporting ~0%.

## Why there is no watermark table here

The rollup RECONCILES a day rather than incrementing counters, so re-running it is a
no-op by construction and there is nothing to remember between runs. Contrast 009,
where idempotency rests on watermark arithmetic plus a settle window.

## Tenancy, and why the natural key is an index rather than a primary key

The panel that reads this is tenant-filtered like every other read path (ADR-041 phase 7.4),
so `company_id` is denormalised here for the same reason it is on `knowledge_access`:
the project→company mapping lives in another service's database and cannot be joined.

It is nullable — 4525 of the live rows predate tenancy stamping — and a nullable column
cannot sit in a PRIMARY KEY. So the natural key is a UNIQUE index with
`NULLS NOT DISTINCT` (PostgreSQL 15+), which is what actually makes "one row per day,
company and tool" true; without it, NULL company rows would be mutually distinct and a
second writer could quietly double every unattributed number.

Revision ID: 013
Revises: 012
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "013"
down_revision = "012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The denominator: per day, per tool, how many searches could be judged at all.
    op.create_table(
        "search_quality_daily",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("company_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("tool_name", sa.Text, nullable=False),
        # These three PARTITION every query-tool search of the day: eligible (result
        # known non-empty — the rate's denominator), empty (known to have found
        # nothing, excluded from the rate but not hidden), unmeasurable (no result
        # fingerprint, so unjudgeable). Totality is load-bearing: it is what lets the
        # rollup read "no rows for this day" as "this day had no searches" instead of
        # "this day was never computed", and so stop recomputing it forever.
        sa.Column(
            "eligible_searches", sa.Integer, nullable=False, server_default="0",
        ),
        sa.Column(
            "empty_searches", sa.Integer, nullable=False, server_default="0",
        ),
        sa.Column(
            "unmeasurable_searches", sa.Integer, nullable=False, server_default="0",
        ),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "uq_search_quality_daily",
        "search_quality_daily",
        ["day", "company_id", "tool_name"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )

    # The numerator, kept as a first_tool x second_tool matrix rather than a single
    # count per tool. On the live corpus 216 of 296 pairs were one cell
    # (`list_knowledge -> list_knowledge`), and a lone total would have hidden that a
    # metric named "dissatisfaction" was mostly one tool being paged through.
    op.create_table(
        "search_followup_daily",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("company_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("first_tool", sa.Text, nullable=False),
        sa.Column("second_tool", sa.Text, nullable=False),
        sa.Column("followups", sa.Integer, nullable=False, server_default="0"),
        # `disjoint` is a tri-state: the agent went elsewhere, refined, or nobody can
        # know (AM-2.2 records no code-entity identifiers). Collapsing unknown into
        # false would fabricate a measurement, so it gets its own column.
        sa.Column("disjoint_true", sa.Integer, nullable=False, server_default="0"),
        sa.Column("disjoint_false", sa.Integer, nullable=False, server_default="0"),
        sa.Column("disjoint_unknown", sa.Integer, nullable=False, server_default="0"),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "uq_search_followup_daily",
        "search_followup_daily",
        ["day", "company_id", "first_tool", "second_tool"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    # "The last N days, for this tenant" is the only query either table exists to serve.
    op.create_index(
        "ix_search_followup_daily_day", "search_followup_daily", ["day", "company_id"],
    )
    op.create_index(
        "ix_search_quality_daily_day", "search_quality_daily", ["day", "company_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_search_quality_daily_day", table_name="search_quality_daily")
    op.drop_index("ix_search_followup_daily_day", table_name="search_followup_daily")
    op.drop_index("uq_search_followup_daily", table_name="search_followup_daily")
    op.drop_index("uq_search_quality_daily", table_name="search_quality_daily")
    op.drop_table("search_followup_daily")
    op.drop_table("search_quality_daily")
