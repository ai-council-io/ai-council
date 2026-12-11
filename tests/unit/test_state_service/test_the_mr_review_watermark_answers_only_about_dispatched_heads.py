"""The watermark the MR sweep compares against, and what it may not be asked.

The sweep (step 6) asks the forge for open merge requests and needs one fact the
forge cannot supply: *did we already spend model time on THIS head?* These are the
storage-side properties that make the answer trustworthy — every one of them was a
defect somewhere else in this repository first.

**What this file does NOT cover, said here because this is where it is read.**
These are unit tests over the repository against a fake session factory; they pin
the SHAPE of what is asked for and stored, not that PostgreSQL honours it. The
composite primary key, the `ON CONFLICT` behaviour and the cascade are properties
of the real database, and only an integration test against one can vouch for them.
So a green run here means "the caller asks the right thing", never "the row cannot
be duplicated".
"""

from __future__ import annotations

import pytest


def test_a_row_exists_only_because_a_review_was_dispatched() -> None:
    """The table has no row for "looked, nothing to do", and that is the point.

    `branch_sync_run` had to separate exactly this: 196 of ~200 of its error rows
    were "this project has no repositories" — a fact about the SWEEP RUN — sitting
    in a channel meant for failures. A watermark row here means a review was
    dispatched for a head; a merge request nobody dispatched for has no row, and
    the absence is the answer rather than a gap.

    Asserted on the MODEL rather than on prose: the columns that would be needed
    to record a look-with-no-dispatch (a timestamp of the look, a "nothing to do"
    flag) must not exist, or the next author will fill them and the two facts
    start sharing a channel again.
    """
    from state_service.models import ProjectMrReviewWatermark

    columns = {c.name for c in ProjectMrReviewWatermark.__table__.columns}
    assert columns == {
        "project_id", "repo_id", "provider_mr_id",
        "reviewed_head_sha", "review_run_id", "dispatched_at",
    }, (
        "the watermark grew or lost a column. If something was ADDED to record "
        "what a sweep run did rather than what an MR's head was, it belongs in a "
        "sweep journal — one table answering two questions is how "
        "'nothing to sweep' and 'the pass failed' came to share one channel."
    )


def test_the_merge_request_is_identified_by_the_forges_own_id() -> None:
    """`number` is display; `provider_mr_id` is identity.

    A merge request is the forge's object, not ours. The pair (repository,
    provider id) survives a rename or a transfer; the number is what a person
    types into a URL and what a provider is free to reassign.
    """
    from state_service.models import ProjectMrReviewWatermark

    key = [c.name for c in ProjectMrReviewWatermark.__table__.primary_key]
    assert key == ["project_id", "repo_id", "provider_mr_id"], (
        f"the primary key is {key}. It must lead with `project_id` — the sweep "
        f"reads every watermark of ONE project per tick and never asks about a "
        f"single merge request, so the leading column IS the index that matters."
    )
    assert "number" not in {c.name for c in ProjectMrReviewWatermark.__table__.columns}


def test_the_head_is_not_nullable_because_no_dispatch_lacks_one() -> None:
    """An empty head would read as "reviewed at no commit", which cannot happen.

    The mirror of migration 058's lesson, pointing the other way: there, NULL was
    REQUIRED because "the runner did not look" had to differ from "the runner
    looked and saw nothing". Here there is no unmeasured population — a row exists
    only because a dispatch named a head — so nullability would invent a third
    state nothing can produce and every reader would have to branch on it.
    """
    from state_service.models import ProjectMrReviewWatermark

    head = ProjectMrReviewWatermark.__table__.columns["reviewed_head_sha"]
    assert head.nullable is False

    run_id = ProjectMrReviewWatermark.__table__.columns["review_run_id"]
    assert run_id.nullable is False, (
        "an empty run id is legitimate — a dispatch accepted without a handle "
        "still consumed the head — so it defaults to empty rather than to NULL"
    )


@pytest.mark.asyncio
async def test_the_sweep_reads_one_projects_watermarks_and_stamps_after_dispatch() -> None:
    """The two calls the sweep makes, and the ORDER their names encode.

    `stamp_mr_review_dispatched` is named for the event it records — a dispatch
    that already happened — rather than `set_watermark`, which reads as something
    a caller may do whenever it likes. The order is the whole protection:

        dispatch, then stamp   a crash between them re-dispatches next tick —
                               wasteful, self-correcting, safe
        stamp, then dispatch   this head is NEVER reviewed, silently

    The same asymmetry `RunReview` turns on when it reads the overlay watermark
    BEFORE the rules, and the branch sweep when it signals before stamping.
    """
    from state_service.models import ProjectMrReviewWatermark
    from state_service.repository import StateRepository

    assert hasattr(StateRepository, "list_mr_review_watermarks")
    assert hasattr(StateRepository, "stamp_mr_review_dispatched"), (
        "the writer must be named for the event it records. A `set_*` name "
        "invites a caller to stamp before dispatching, which is the one order "
        "that loses a review permanently."
    )
    assert not hasattr(StateRepository, "set_mr_review_watermark")
    assert ProjectMrReviewWatermark.__tablename__ == "project_mr_review_watermark"
