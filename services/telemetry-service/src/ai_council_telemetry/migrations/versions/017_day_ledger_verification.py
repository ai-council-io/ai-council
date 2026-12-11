"""Give both daily aggregates the same ledger, and an audit column (AF-116, AF-90).

## `verified_at` — the aggregate learns to check itself

The day fingerprint (ADR-066) answers "did the RAW events change". That keeps the
aggregate CURRENT and cannot keep it CORRECT: it is computed from raw rows, so it is
blind to the aggregate drifting away from them. Measured during AF-25/AF-26: one
`UPDATE knowledge_access_daily SET hook_count = hook_count + 7`, then a triggered
sweep that completed — `disagree` still 1. A bad migration or a hand-edit was
permanent.

`verified_at` records when a day was last recomputed from raw and found to agree, so
each pass can re-audit the days it has looked at least recently. NULL means "never
audited", which is every existing row, and the selection treats that as longest-ago —
so the backlog drains oldest-first rather than never.

## `search_quality_day` — the sibling stops guessing

`rollup_search_followups` decided which days to visit by taking "today and yesterday"
plus any day with no aggregate row. That is a GUESS about how late an event can be,
and it is the guess AF-15/AF-16 already cost this project once: a row that arrives
today carrying a `started_at` from last week is invisible to it forever. It also
grouped by `date(started_at)`, which follows the session's `TimeZone` while the day
boundaries are built in UTC — AF-15 again, by another mechanism.

This table gives that aggregate the same fingerprint ledger its sibling has, so one
engine now serves both instead of two sweeps of different quality.

The fingerprint counts rows by `client_name` (agent clients) and NOT by tool, because
the reconcile reads the day unfiltered by tool on purpose — filtering there would make
non-adjacent calls adjacent and invent follow-ups. Fingerprinting a narrower set than
the reconcile reads would leave changes invisible.

Revision ID: 017
Revises: 016
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "017"
down_revision = "016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "knowledge_access_day",
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Why a day stopped being recomputable, stamped by the sweep so a READER of the
    # aggregate can see that part of it is frozen (AF-89). The sweep already knew; it
    # only ever said so in a log line, and a number that reaches a log reaches nobody.
    op.add_column(
        "knowledge_access_day",
        sa.Column("frozen_reason", sa.Text(), nullable=True),
    )
    op.create_table(
        "search_quality_day",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("tool_rows", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "tool_id_sum", sa.Numeric(38, 0), nullable=False, server_default="0",
        ),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("frozen_reason", sa.Text(), nullable=True),
    )
    # Deliberately NOT seeded from `search_quality_daily`. A ledger row asserts "this
    # day was reconciled from a raw set that looked like THIS", and nothing here knows
    # what the old sweep saw. Leaving it empty makes every day within the horizon due
    # once, which recomputes them from raw and writes the same numbers — the aggregate
    # is a reconcile, so a redundant pass costs time and changes nothing.


def downgrade() -> None:
    op.drop_table("search_quality_day")
    op.drop_column("knowledge_access_day", "frozen_reason")
    op.drop_column("knowledge_access_day", "verified_at")
