"""What the client says it SHOWED, beside what the server says it SENT (Lever 4).

`knowledge_access_daily.hook_count` counts deliveries, and a delivery is not a read.
The event is emitted when api-gateway BUILDS the context response, so a formatter
crash, an empty render and a body the renderer demoted to a bare name all record
identically to a whole entry arriving in front of an agent. Measured on the live
install before this migration: of 1 429 delivery/render pairs, 819 were confirmed shown
(57 %), **314 were proven ghosts (21 %)**, and 296 could not be established either way.

So the client now reports back — `knowledge_rendered`, four tiers partitioning the
entries one delivery carried — and this migration gives that report somewhere to land.

## The four columns are NOT NULL DEFAULT 0, and that is not the tri-state failing

`hook_count` keeps its meaning exactly: the server's record. The value of the new
columns is the RESIDUAL, `hook_count - (shown_whole + shown_quoted + shown_named +
not_shown)` — and that residual covers TWO different facts, which is the one thing a
reader of this file must not merge:

    reported      shown_whole + shown_quoted + shown_named + not_shown
    unreportable  landed on a day older than this tenant's FIRST render report
    unreported    hook_count - unreportable - reported

Only the third is evidence that a report went missing. At the ROW level "no report" and
"a report of zero" really are the same fact, so a nullable column would buy nothing and
cost every reader a branch. The distinction that matters lives one layer up:
`list_knowledge_access` computes the watermark and returns `unreportable_hook_count`
beside the tiers, and the panel divides by `hook_count - unreportable_hook_count`. Four
zeros against a positive REPORTABLE count mean UNREPORTED, and that renders as an em
dash rather than as a rate
(`a-metric-that-cannot-be-computed-says-so-and-never-reports-zero`).

Backfill is therefore not merely unnecessary but impossible: nothing anywhere records
what an older client did with a delivery. Existing rows take the default — and they are
UNREPORTABLE, not unreported. Measured on the live install 2026-09-09, before the
watermark existed: a residual of 46 365 across 6 140 rows, 100 % of it from days older
than the first render report. Every unit of it read as a lost report, and not one was.

## Why the partial index is rebuilt rather than left alone

`ix_client_hook_event_delivers_occurred` (migration 021) was
`WHERE event_type = 'knowledge_delivered'`. The reconcile now reads both event types in
one query, and a partial index whose predicate is NARROWER than the query's is simply
not used — silently, with the planner falling back to reading every partition in the
horizon. That is precisely the cost AF-92 measured and 021 removed: 3 492 buffers ≈ 27 MB
per pass, 96 passes a day, against a 128 MB `shared_buffers`. So the index is dropped
and recreated with the wide predicate, matching `HOOK_DELIVERS_OR_RENDERS` on the model.

`tests/integration/test_knowledge_access_rollup.py::TestTheReconcileDoesNotScanTheHorizon`
runs the real migration and asserts the planner actually chooses an index-only scan, so
a predicate that drifts from the query fails there rather than becoming a quiet seq scan.

## One consequence, stated rather than discovered later

The day FINGERPRINT is computed from the same widened predicate, so every day inside the
400-day horizon disagrees with its ledger entry once and is recomputed from raw. That
rewrites those days with what they already held — the fold is unchanged for a day with
no render rows — and costs one sweep. It is the same rule the rollup module states for
the other direction: a change to what a day is built FROM must reach
`knowledge_access_day`, or the aggregate keeps answering from a fingerprint that no
longer describes its inputs.

`client_hook_event` is month-partitioned; `CREATE INDEX` on the partitioned parent
cascades to every existing partition and is inherited by any created later, so there is
no partition list for anyone to keep in step.

Revision ID: 022
Revises: 021
"""

from __future__ import annotations

from alembic import op

revision = "022"
down_revision = "021"

#: Named once and used by both directions, so the two cannot disagree about which
#: columns this migration owns.
_TIER_COLUMNS = ("shown_whole", "shown_quoted", "shown_named", "not_shown")


def upgrade() -> None:
    for column in _TIER_COLUMNS:
        op.execute(
            "ALTER TABLE knowledge_access_daily "
            f"ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0",
        )

    op.execute("DROP INDEX IF EXISTS ix_client_hook_event_delivers_occurred")
    op.execute(
        "CREATE INDEX ix_client_hook_event_delivers_occurred "
        "ON client_hook_event (occurred_at, id) "
        "WHERE event_type IN ('knowledge_delivered', 'knowledge_rendered')",
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_client_hook_event_delivers_occurred")
    op.execute(
        "CREATE INDEX ix_client_hook_event_delivers_occurred "
        "ON client_hook_event (occurred_at, id) "
        "WHERE event_type = 'knowledge_delivered'",
    )
    for column in _TIER_COLUMNS:
        op.execute(f"ALTER TABLE knowledge_access_daily DROP COLUMN {column}")
