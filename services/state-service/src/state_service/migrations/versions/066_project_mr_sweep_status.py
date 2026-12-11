"""What the MR sweep saw on its last look at each project (ADR-147).

The sweep's output lived only in Temporal's history, so an administrator asking
"is merge-request review working here, and why was !12 not reviewed?" had nowhere
in the product to look — the shape the admin-observability rule forbids.

Three tables, one per subject of that question, because the three change at
different moments and none of them is a sweep JOURNAL:

    project_mr_sweep                  one row per project: when the last look was,
                                      how often looks happen (the sweep states it),
                                      and why the last one stopped, if it did
    project_mr_sweep_repository       one row per repository a look reached: read,
                                      could not be read (with the cause), no forge
    project_mr_sweep_merge_request    one row per open merge request of a READ
                                      repository, with what the look did about it

**Latest state, not history.** Each look REPLACES what the previous one said. A
per-tick journal in the `branch_sync_run` shape would be ~288 rows a day for every
watched project, to answer "what is the state now" — which the latest row answers
alone. Temporal keeps the history for whoever needs a past tick.

**A repository that could not be read keeps its merge-request rows.** They are from
the last look that COULD read it and keep that look's time. Replacing them with
nothing would turn "we could not ask" into "there are none" — the conflation the
sweep already refuses in its own counts.

**Not the watermark.** `project_mr_review_watermark` (060) records a DISPATCH and
nothing else, and its docstring forbids a look-with-no-dispatch there. These rows are
facts about looks; the reader joins them to the watermark, never folds them into it.

**No CHECK on `state` / `outcome`.** The vocabulary is the proto enums
(`MrSweepRepositoryState`, `MrSweepOutcome`), and state-service converts through them
on both the write and the read, so a value outside them cannot be written by the
product. A CHECK here would be a second copy of the enum that a new value would have
to remember.

Revision ID: 066
Revises: 065
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "066"
down_revision = "065"
branch_labels = None
depends_on = None


def _project_fk() -> sa.Column:
    return sa.Column(
        "project_id",
        UUID(as_uuid=False),
        sa.ForeignKey("projects.id", ondelete="CASCADE"),
        primary_key=True,
    )


def _repo_fk() -> sa.Column:
    return sa.Column(
        "repo_id",
        UUID(as_uuid=False),
        sa.ForeignKey("repositories.id", ondelete="CASCADE"),
        primary_key=True,
    )


def upgrade() -> None:
    op.create_table(
        "project_mr_sweep",
        _project_fk(),
        sa.Column("swept_at", sa.DateTime(timezone=True), nullable=False),
        # 0 means the sweep did not say; the reader then cannot judge staleness
        # and must say so rather than guess an interval.
        sa.Column("interval_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failure", sa.Text(), nullable=False, server_default=""),
    )
    op.create_table(
        "project_mr_sweep_repository",
        _project_fk(),
        _repo_fk(),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("cause", sa.Text(), nullable=False, server_default=""),
        # NULL unless the forge was read: "could not ask" and "no forge" have no
        # count, and a 0 there would read as "asked, none open".
        sa.Column("open_merge_requests", sa.Integer(), nullable=True),
        sa.Column("capped", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "project_mr_sweep_merge_request",
        _project_fk(),
        _repo_fk(),
        sa.Column("provider_mr_id", sa.String(255), primary_key=True),
        sa.Column("number", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("title", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_branch", sa.Text(), nullable=False, server_default=""),
        sa.Column("head_sha", sa.String(64), nullable=False, server_default=""),
        sa.Column("web_url", sa.Text(), nullable=False, server_default=""),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("cause", sa.Text(), nullable=False, server_default=""),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    )
    # Every read is "this project, all of it", which each table's composite
    # primary key already serves through its leading column — no second index.


def downgrade() -> None:
    op.drop_table("project_mr_sweep_merge_request")
    op.drop_table("project_mr_sweep_repository")
    op.drop_table("project_mr_sweep")
