"""knowledge_access_daily: how much of a day's push went to a client that never spoke.

The four tier columns (migration 022) answer *what did the client do with it*. This
column answers the question underneath: *was there a client saying anything at all?*

`unreportable_hook_count` is computed at READ time from a tenant-wide watermark — the
first day this company saw any render report. That watermark cannot see a silent
client: the moment ONE session reports, every OTHER session's deliveries become
"reportable" and land in the residual a reader is told means a report went missing.

Measured live 2026-09-09, restricted to days at or after the watermark:

    day          deliveries   from sessions that reported nothing that day
    2026-09-08          921                                           443
    2026-09-09          689                                             0

443 of 921 deliveries the panel called lost, from clients that never spoke. The
2026-09-09 zero is the control that makes the 443 mean something: the axis is not a
constant, and on a day when every delivering session also reported it says so.

## Why a stored column rather than another read-time expression

Session identity does not survive the aggregate. `knowledge_access_daily` is keyed by
`(day, company_id, fqn)` and carries no session, so no reader downstream can recompute
this. The FOLD is the only place that still holds the raw events, and it recomputes a
whole day at a time — which is also why the unit is (session, DAY) rather than
(session, ever): a per-lifetime answer would retroactively rewrite finished days, while
a per-day answer is stable under re-fold.

That same recompute is what bounds this column's error. A client whose report is still
in its outbox when the day folds is counted silent, and the report carries the RENDER
timestamp, so posting it late — midnight crossed or not — makes its own day due again
and the count corrects itself. The miscount survives only on a day nothing can
recompute, and such a day is already reported as frozen.

## Backfill

None, deliberately. The fold reconciles a day from its raw events and REPLACES its
rows, so any day still inside the raw-event horizon corrects itself on its next pass.
Days whose raw events are gone keep a zero here, and a zero means "we did not measure
this" for exactly the population the row already reports as frozen — writing a
manufactured number for them is the failure this column exists to remove.

Reverting drops the column; the read path then falls back to the watermark alone,
which is the behaviour before this migration.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "023"
down_revision = "022"
branch_labels = None
depends_on = None

_TABLE = "knowledge_access_daily"
_COLUMN = "silent_client_hook_count"


def upgrade() -> None:
    # NOT NULL with a server-side zero, matching the tier columns: at ROW level
    # "absent" and "zero" really are the same fact, and the tri-state lives one layer
    # up where the residual is computed and rendered as an em dash.
    op.add_column(
        _TABLE,
        sa.Column(_COLUMN, sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column(_TABLE, _COLUMN)
