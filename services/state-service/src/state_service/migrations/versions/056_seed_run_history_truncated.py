"""The seed journal reports truncation as a flag, not as a count it cannot compute (AF-71).

``knowledge_seed_run.skipped_over_cap`` was an ``INTEGER NOT NULL DEFAULT 0`` whose name
promised a quantity and whose value could only ever be 0 or 1: the seed activity asks the
forge for ``cap + 1`` merge requests precisely so it can report the FACT of truncation without
paying for a full enumeration, and ``max(0, len(mrs) - cap)`` over such a listing is bounded to
one. Measured over the whole journal on 2026-08-27 — 251 runs, 41 repositories,
``max(skipped_over_cap) = 1`` — while `huge-crm` had 5 705 merges sitting outside the seed window.
An operator reading the journal could not tell one dropped merge request from two hundred.

The column also asserted the wrong thing on failure. A run that could not reach the forge
journalled ``0`` — "nothing was left out" — about a listing it never received, which is the
same shape as the defect AF-72 fixed one field over: two outcomes made indistinguishable by a
value that cannot express "nobody looked".

So the replacement is a NULLABLE BOOLEAN, and the third state is the point: TRUE the cap cut
the history short, FALSE it did not, NULL the run never enumerated the history. Project MUST
``a-metric-that-cannot-be-computed-says-so-and-never-reports-zero``.

Existing rows are converted rather than dropped, and the two branches are derived from the
reason the run recorded, which is the only evidence those rows carry about whether the forge
answered. A reason starting with ``could not list merged MRs`` is the activity's own wording
for "we never got a listing" (`seed_knowledge_from_history`), so those rows become NULL; every
other row had a listing, and its flag is ``skipped_over_cap > 0``.

Revision ID: 056
Revises: 055
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "056"
down_revision = "055"
branch_labels = None
depends_on = None

_TABLE = "knowledge_seed_run"

#: The activity's own wording for a run that never got a listing. Kept as a literal here on
#: purpose: a migration must keep meaning the same thing when the code above it is reworded.
_NEVER_REACHED_THE_FORGE = "could not list merged MRs%"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("history_truncated", sa.Boolean(), nullable=True))
    op.execute(
        sa.text(
            f"UPDATE {_TABLE} SET history_truncated = (skipped_over_cap > 0) "  # noqa: S608
            "WHERE reason NOT LIKE :never_reached OR reason IS NULL",
        ).bindparams(never_reached=_NEVER_REACHED_THE_FORGE),
    )
    op.drop_column(_TABLE, "skipped_over_cap")


def downgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column(
            "skipped_over_cap", sa.Integer(), nullable=False, server_default="0",
        ),
    )
    # The old column cannot carry the third state, so NULL collapses into 0 — which is the
    # defect this migration removed. Named here so a downgrade is a known loss of meaning
    # rather than a silent one.
    op.execute(
        f"UPDATE {_TABLE} SET skipped_over_cap = 1 WHERE history_truncated IS TRUE",  # noqa: S608
    )
    op.drop_column(_TABLE, "history_truncated")
