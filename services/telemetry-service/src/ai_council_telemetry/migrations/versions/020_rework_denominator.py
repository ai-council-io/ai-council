"""The rework rate gets the denominator it was computed over (AF-374).

## What was wrong

`rework_rate` answers "of the files this session edited, how many did somebody touch again
within 24 hours?", and it was stored as a bare double with no way to be absent. Two
consequences, both of which made the healthiest-looking value the least trustworthy one:

* the producer divided by `len(edited_files)` and fell back to `0.0` on an empty list, so a
  session nothing could be measured about scored a perfect rate;
* the outcome row is CREATED by the hourly evaluation and the rate only arrives 24 hours
  later from a separate workflow — but the converter wrote every proto field on every
  write, so between those two moments the column held a fabricated `0.0` rather than
  nothing. Measured on the reference stand before this migration: 174 of 238 rows sat at
  exactly 0.0, and no query over the table could separate a measurement from a default.

## What this migration does, and what it deliberately does not

Adds `rework_denominator`, nullable. Present and above zero means the rate beside it was
computed over that many files; zero means the rate is not a number at all; NULL means
nobody recorded a denominator. One predicate answers all three — `ai_council_shared.rework.
is_measurable` — so the producer and a reader holding only the row cannot disagree.

**The existing rows are not backfilled, and their 0.0 is left alone.** Both halves are
deliberate:

* a backfilled denominator would assert a count nobody took. `received_at = occurred_at`
  was refused for the same reason in migration 011 (AF-93);
* rewriting the existing zeros to NULL would destroy any that WERE genuine measurements,
  and the table itself cannot tell which — that indistinguishability is the defect being
  fixed, not a licence to guess retroactively.

Their NULL denominator is what makes them honest: a reader asks `is_measurable` and gets
False, and the surface prints an em dash. The rows are readable as "not known" without a
single value being changed, which is exactly what they are.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "020"
down_revision = "019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "session_outcome",
        sa.Column("rework_denominator", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("session_outcome", "rework_denominator")
