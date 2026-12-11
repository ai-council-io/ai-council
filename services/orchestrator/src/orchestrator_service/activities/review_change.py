"""Measuring WHAT a review covers, in the one container that can measure it.

`changed_files` has been able to answer "which files differ between two commits,
and what is each one's content" since it was written, and nothing in production
ever called it. This activity is that caller.

**Where it runs is not a preference** (measured 2026-09-02, live install)::

    orchestrator       git=yes   /clones=rw     <- here
    review-service     git=no    /clones=none   <- where the run is planned
    mcp-server         git=no    /clones=none

review-service plans the run and cannot read a tree; the orchestrator holds git
and the volume. So the address travels one way and the file list travels back,
which is the same division `resolve_review_bases` already makes for the clone.

## What it must NOT carry back, and why that is the point

The hunks. A five-hundred file change is roughly a megabyte and a half of diff
against about thirty kilobytes of paths, and both a Temporal payload and a gRPC
message are bounded — so returning the material would put the whole diff on the
return leg of the hop it was moved off in order to avoid. The reviewer reads its
own checkout, and review-service asks for the hunks of the groups that found
something once it knows which those are.

**The ceiling is measured**, and it is a Temporal default nobody configured:
2 MiB refuses the start outright, 512 KiB logs a warning on every one. The
numbers, the probes that produced them and what they cost this design live once,
in `ai_council_shared.workflows.review_change` — restating them here would be a
second copy to drift when the Temporal pin next moves them.

## What it does not do

It does not materialise anything. The prologue that runs before it has already
put the clone where this reads, so a missing tree here is a broken ORDERING, and
it is reported as a refusal rather than repaired — a read that silently created
what it was supposed to find would hide the defect and fetch under a budget
sized for a diff.
"""

from __future__ import annotations

import logging

from ai_council_shared.git_branches.changes import changed_files
from ai_council_shared.git_branches.clones import tree_unreadable_reason
from ai_council_shared.git_branches.runner import GIT_TIMEOUT_SECONDS
from ai_council_shared.staging import REVIEW_MATERIAL_AREA, StagingArea
from ai_council_shared.temporal_wire import wire_bytes
from ai_council_shared.workflows.review_change import (
    REVIEW_CHANGE_ANSWER_CAP_BYTES,
    ReviewChangeMeasurement,
)
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@activity.defn
async def measure_review_change(
    project_id: str, repo_id: str, base: str, head: str,
) -> ReviewChangeMeasurement:
    """The files between *base* and *head*, or the reason none could be named.

    The path is COMPOSED from the two ids and then CONTAINED, never accepted:
    `project_id` and `repo_id` are SEGMENTS, and there is no parameter here that
    can name a directory. The volume one level up holds every project's analysis
    clone — a tree that moves under the reader, and shallow on six of the
    repositories on this stand, which answers "absent" for a commit the remote
    plainly has.

    Errors are data, never exceptions. A run whose range git refused has an
    answer for its reader; losing the workflow over it would replace a sentence
    the reader can act on with a Temporal failure that names the wrong layer.

    Both ends are echoed back. They are what the file list is TRUE OF, and a
    caller that re-derived them on its own side would hold two answers to one
    question with nothing keeping them together.
    """
    area = StagingArea(settings.clones_dir, REVIEW_MATERIAL_AREA)
    repo_dir = area.path(project_id, repo_id)
    if area.contain(repo_dir) is None:
        # `path` uses segments as given, so a `..` walks out of the area. The
        # same hole `ensure_material` closes with the same call, and what a climb
        # reaches is every project's analysis clone.
        return _refused(
            base, head,
            f"{repo_dir} lies outside the review material area ({area.root})",
        )
    unreadable = tree_unreadable_reason(repo_dir)
    if unreadable:
        # Asked of the FILESYSTEM before git, because git cannot keep these
        # apart: "there is no repository here" and "that commit is not in this
        # history" are the same fatal exit, and only the first means the run
        # reached this activity before its material was staged.
        return _refused(base, head, (
            f"the review clone is not readable: {unreadable}. Root cause: the "
            f"material for this review was not staged before it was measured. "
            f"Next step: this is a Council defect, not a repository or grant "
            f"problem — report the run id."
        ))
    answer = await changed_files(repo_dir, base=base, head=head)
    if answer.unreadable_reason:
        return _refused(base, head, (
            f"git could not read {base}..{head} in the review clone: "
            f"{answer.unreadable_reason}"
        ))
    logger.info(
        "review change %s/%s %s..%s: %d file(s)",
        project_id, repo_id, base[:12], head[:12], len(answer.files),
    )
    measurement = ReviewChangeMeasurement(
        files=list(answer.files), base_sha=base, head_sha=head,
    )
    weight = wire_bytes(measurement)
    if weight > REVIEW_CHANGE_ANSWER_CAP_BYTES:
        # Refused by COUNT, before the answer could meet Temporal's 2 MiB result wall one hop
        # from anyone who can act on it: the size of the change is what the person controls.
        most = len(answer.files) * REVIEW_CHANGE_ANSWER_CAP_BYTES // weight
        return _refused(base, head, (
            f"the change between {base[:12]} and {head[:12]} has {len(answer.files)} files, "
            f"and one review carries at most about {most}: the list alone weighs {weight} "
            f"bytes as Temporal would carry it, over the {REVIEW_CHANGE_ANSWER_CAP_BYTES}-byte "
            f"cap one measurement may hand back. Nothing was reviewed. Next step: review this "
            f"work as smaller merge requests"
        ))
    return measurement


def _refused(base: str, head: str, reason: str) -> ReviewChangeMeasurement:
    """A measurement that did not happen, still saying which ends it is about.

    The ends survive a refusal deliberately: an empty file list is also what a
    branch that differs by nothing produces, and a reader who cannot see which
    read failed cannot tell the two apart at all.
    """
    logger.warning("review change not measured: %s", reason)
    return ReviewChangeMeasurement(base_sha=base, head_sha=head, reason=reason)


#: What a workflow must give this activity as `start_to_close_timeout`.
#:
#: Derived from the bound the git call carries itself, never a second literal: a
#: Temporal cap at or below it kills the diff mid-read and reports a timeout that
#: names Temporal rather than the repository. The margin mirrors
#: `deadline_for_budget` — the inner bound fires first, so the caller gets the
#: specific reason instead of a bare cancellation.
#:
#: Deliberately NOT named `*_BUDGET_S`. That suffix is the roster key of
#: `test_activity_budget_deadlines.py`, which then asserts the carrier opens a
#: gRPC stub through `deadline_for_budget` of this same constant. This activity
#: opens no stub — it spends its allowance on git — so the suffix would assert
#: two things that are false. Precedent:
#: `RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS`.
MEASURE_REVIEW_CHANGE_START_TO_CLOSE_SECONDS = GIT_TIMEOUT_SECONDS + 30
