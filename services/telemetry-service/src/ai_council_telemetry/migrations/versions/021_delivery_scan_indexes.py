"""Partial indexes that keep the reconcile's cost proportional to DELIVERIES (AF-92).

`rollup_knowledge_access` fires every 15 minutes and fingerprints the WHOLE 400-day
horizon — that is deliberate, because the fingerprint is what notices a raw day
changing, and narrowing it to a hot window would trade that away. What it should not
have to do is read every row in the horizon to find the few that delivered knowledge.

Measured on the live install 2026-08-26, before this migration:

    mcp_tool_call       41 285 rows,  26 MB,  11 428 delivering  (28%)
    client_hook_event   48 181 rows,  20 MB,   3 623 delivering  (7.5%)

    fingerprint pass, both sources    3 492 buffers ~ 27 MB,  ~153 ms
    shared_buffers                                   128 MB
    growth at the measured rate (1 101 + 810 rows/day)   ~634 kB/day

So one pass already touches a fifth of the buffer pool, 96 times a day, and the share
grows monotonically until the horizon fills. The audit item named the symptom
correctly — the first thing to suffer is not this query but the p95 of a live screen
whose pages keep being evicted.

Verified on a scratch copy of the largest partition, with a control:

    seq scan                             1234 blocks   82.5 ms
    partial index, index-only scan          1 block    38.3 ms   Heap Fetches: 0
    same index present but FORBIDDEN     1234 blocks   80.8 ms

The third row is what makes the second attributable to the index rather than to a warm
cache. `ix_mcp_tool_call_delivers_started` came out 368 kB against a 9 880 kB heap.

## Why an index rather than the hot window the audit proposed

A hot-window fingerprint would work — the rotating audit slice already sweeps the whole
horizon once a day, so the tail would still be covered within 24 h rather than 15 min.
It is not free, though: `select_due_days` reads "day absent from raw" as *its rows were
erased* and freezes it, so narrowing `raw` without also teaching it the difference
between "not examined this pass" and "gone" would stamp `frozen_reason='raw_gone'` on
the entire tail — destroying the only surviving record of days whose raw events are
perfectly present. The index buys more (the scan drops by three orders of magnitude
rather than by ten) and changes no semantics at all.

BRIN was the other half of the audit's proposal. On its own it cannot help: the query's
range IS the whole horizon, so any index over `started_at` alone returns every row.
Paired with a hot window it would prune within the hot partition — coherent, but that
pairing is what the paragraph above declines.

## The predicate is not restated here by accident

`postgresql_where` on the models is built from `TOOL_DELIVERS_KNOWLEDGE` /
`HOOK_DELIVERS_KNOWLEDGE`, the same objects the fingerprint and the recompute use, so
those three cannot drift. A migration is a frozen snapshot of a moment and must not
import a live model, so the SQL below is a deliberate copy — and the thing that keeps
it honest is not this comment but
`tests/integration/test_knowledge_access_rollup.py::TestTheReconcileDoesNotScanTheHorizon`,
which runs the real migration and asserts the planner ACTUALLY chooses an index-only
scan. A predicate that drifts produces no error, only a silent return to the seq scan.

Both tables are month-partitioned; `CREATE INDEX` on a partitioned parent is a
partitioned index and cascades to every existing partition, and a partition created
later with `PARTITION OF` inherits it — so there is no list of partitions for anyone to
keep in step.

Revision ID: 021
Revises: 020
"""

from __future__ import annotations

from alembic import op

revision = "021"
down_revision = "020"


def upgrade() -> None:
    op.execute(
        "CREATE INDEX ix_mcp_tool_call_delivers_started "
        "ON mcp_tool_call (started_at, id) "
        "WHERE jsonb_typeof(delivered_knowledge) = 'array' "
        "AND delivered_knowledge != '[]'::jsonb",
    )
    op.execute(
        "CREATE INDEX ix_client_hook_event_delivers_occurred "
        "ON client_hook_event (occurred_at, id) "
        "WHERE event_type = 'knowledge_delivered'",
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_client_hook_event_delivers_occurred")
    op.execute("DROP INDEX IF EXISTS ix_mcp_tool_call_delivers_started")
