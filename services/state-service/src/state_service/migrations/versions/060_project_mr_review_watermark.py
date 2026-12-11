"""Which head of which merge request a review has already been dispatched for.

The `last_polled_sha` of step 6: the MR sweep asks the forge for open merge
requests, and needs one fact per MR that the forge cannot supply — *did we already
spend model time on THIS head?* Without it the sweep re-dispatches every watched
MR on every tick.

**Why `head_sha` and not `updated_at`.** An MR moves for reasons a review does not
care about — a title edit, a label, a comment. The head is the only value that
answers "is there different code to judge", and it arrives in the LIST response, so
comparing against it costs no extra forge call (measured 2026-09-02: the list
element's `sha` equalled the detail response's `diff_refs.head_sha` on 8 of 8, and
differed from `merge_commit_sha` in the same element — so the two are not the same
field wearing two names).

**The row is written AFTER the review is dispatched, never before.** The asymmetry
is the whole protection, and it is the same one `RunReview` and the branch sweep
already turn on:

    dispatch, then stamp   a crash between them re-dispatches next tick —
                           wasteful, self-correcting, safe
    stamp, then dispatch   a crash between them means this head is NEVER
                           reviewed, silently, for as long as it stays the head

**No foreign key on `mr_iid`, and `provider_mr_id` is the identity.** A merge
request is the forge's object, not ours; `number` is display. The pair
(repository, provider id) is what survives a rename or a transfer.

**Nothing here records "the sweep looked and there was nothing to do".** That is a
fact about a SWEEP RUN, not about an MR, and putting it here would invent rows for
merge requests that do not exist — the shape `branch_sync_run` had to separate when
196 of ~200 of its error rows turned out to be "this project has no repositories".

Revision ID: 060
Revises: 059
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "060"
down_revision = "059"
branch_labels = None
depends_on = None

_TABLE = "project_mr_review_watermark"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column(
            "project_id",
            UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "repo_id",
            UUID(as_uuid=False),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("provider_mr_id", sa.String(255), primary_key=True),
        # The head the last dispatched review was for. Never empty on a live row:
        # a row exists only because a review was dispatched, and a dispatch names
        # a head. An empty string would read as "reviewed at no commit", which is
        # not a state this sweep can produce.
        sa.Column("reviewed_head_sha", sa.String(64), nullable=False),
        # The run the dispatch handed back, so an operator asking "why was this MR
        # reviewed" has somewhere to go. Empty is legitimate: a dispatch that was
        # accepted without a handle still consumed the head.
        sa.Column("review_run_id", sa.String(64), nullable=False, server_default=""),
        sa.Column(
            "dispatched_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    # The sweep reads every watermark of ONE project per tick and compares in
    # memory; it never asks about a single MR. So the index that matters is the
    # project prefix, which the composite primary key already provides as its
    # leading column — no second index is created, deliberately.


def downgrade() -> None:
    op.drop_table(_TABLE)
