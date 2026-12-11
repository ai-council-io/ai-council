"""Separate "nothing to sweep" from "the pass failed" (audit AF-255).

A project with no repositories has nothing for the branch sweep to do. That is a fact about
the PROJECT, not a failure of the pass — and it travelled in ``errors`` because the row had
nowhere else to put it.

Measured on the live install before this change: 196 of roughly 200 error rows were the single
sentence "the project has no repositories to read branches from", written 98 times each for two
empty projects. Any install-wide view of "which sweeps are failing" would therefore have opened
full of false alarms with the real failures buried underneath.

Existing rows are backfilled from the error text itself, because that text is the only record
of which past passes were this case — and leaving them ``false`` would keep asserting that 196
passes failed.

Revision ID: 054
Revises: 053
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

logger = logging.getLogger("alembic.runtime.migration")

revision = "054"
down_revision = "053"
branch_labels = None
depends_on = None

#: The exact sentence the orchestrator wrote for this case. Matched in full rather than by a
#: keyword: a substring like "repositories" also appears in the genuinely-failed variant
#: ("none of the project's N repositories carry a repository id"), which must stay an error.
_SENTENCE = "the project has no repositories to read branches from"


def upgrade() -> None:
    op.add_column(
        "branch_sync_run",
        sa.Column(
            "nothing_to_sweep",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )

    bind = op.get_bind()
    # Counted BEFORE and reported, because this backfill INFERS from a message string that
    # nobody guarantees. If the orchestrator's wording ever drifted, the rows it wrote under
    # the old spelling stay `nothing_to_sweep = false` and go on looking like real failures —
    # a zero by non-recognition, indistinguishable from a zero by cleanliness. The two counts
    # below are the only place that difference can show, so they are logged even when equal.
    single = bind.execute(
        sa.text(
            "SELECT count(*) FROM branch_sync_run "
            "WHERE jsonb_array_length(errors) = 1",
        ),
    ).scalar_one()
    converted = bind.execute(
        sa.text(
            "UPDATE branch_sync_run SET nothing_to_sweep = true, errors = '[]'::jsonb "
            "WHERE errors = jsonb_build_array(CAST(:sentence AS text))",
        ),
        {"sentence": _SENTENCE},
    ).rowcount
    logger.info(
        "054: %d row(s) carried exactly one error; %d matched the known "
        "'nothing to sweep' sentence and were converted, %d were left as errors",
        single, converted, single - converted,
    )


def downgrade() -> None:
    # The sentence goes back where it came from, so a downgrade loses nothing it can restore.
    op.get_bind().execute(
        sa.text(
            "UPDATE branch_sync_run SET errors = jsonb_build_array(CAST(:sentence AS text)) "
            "WHERE nothing_to_sweep AND errors = '[]'::jsonb",
        ),
        {"sentence": _SENTENCE},
    )
    op.drop_column("branch_sync_run", "nothing_to_sweep")
