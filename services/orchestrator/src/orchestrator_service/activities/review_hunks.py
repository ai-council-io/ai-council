"""Reading the MATERIAL of a few files, in the one container that holds git.

The second half of the branch road's split. `measure_review_change` answers
"which files differ" — the denominator a run is planned from — and this answers
"what changed inside these ones", asked only once review-service knows which
groups actually produced findings.

Splitting one question into two asks is not a courtesy to the network. The whole
diff of a five-hundred file change is roughly a megabyte and a half, and a
Temporal payload on this stand refuses at 2 MiB and logs a warning on every start
above 512 KiB — both server defaults nobody configured, measured and probed in
`ai_council_shared.workflows.review_change`. Fetching the material of the few
files a finding will be placed on keeps the return leg proportional to the
answer rather than to the change.

## One answer is one page (ADR-169)

The answer is bounded by its DOER: `page_of_hunks` carries files while they fit
`REVIEW_HUNKS_ANSWER_CAP_BYTES` as Temporal will carry them, says where it stopped, and names a
file too heavy for any answer. Before, every file a finding named came back in one result — at
ten times big-crm's largest run, ~15 MB against a 2 MiB wall.

## What this does NOT do

It does not decide anything about the material. A binary file and a pure rename
come back from `diff_hunks` as an absence with no reason, and this activity
passes that through unchanged — the WAIVER lives in `review_service.domain.run`,
which is where the unit and its ledger are. Two places deciding "there is nothing
to review here" would be two answers to one question, and the one that ran second
would silently win.

It also materialises nothing of its own: the workflow's shared prologue has put
the clone where this reads, so a missing tree is a broken ORDERING and is
reported as a refusal rather than repaired.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from ai_council_shared.git_branches.changes import diff_hunks
from ai_council_shared.git_branches.clones import tree_unreadable_reason
from ai_council_shared.git_branches.diff_text import ChangedFile, DiffHunk
from ai_council_shared.git_branches.runner import GIT_TIMEOUT_SECONDS
from ai_council_shared.staging import REVIEW_MATERIAL_AREA, StagingArea
from ai_council_shared.temporal_wire import wire_bytes
from ai_council_shared.workflows.review_change import (
    REVIEW_HUNKS_ANSWER_CAP_BYTES,
    ReviewHunksMeasurement,
)
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@activity.defn
async def measure_review_hunks(
    project_id: str, repo_id: str, base: str, head: str,
    files: list[ChangedFile],
) -> ReviewHunksMeasurement:
    """The hunks of *files* between *base* and *head*, or why none were read.

    The path is COMPOSED from the two ids and then CONTAINED, never accepted —
    the same hole `ensure_material` closes with the same call, and what a `..`
    climb reaches is every project's analysis clone.

    ``files`` names WHICH material, and it is never a wildcard: an empty list
    reads nothing and says nothing was asked for, rather than falling back to the
    whole diff. `diff_hunks` builds the pathspec from both ends of each file, so
    a rename is still recognised as one.

    Errors are data, never exceptions, for the reason the sibling activity gives:
    a run whose range git refused has an answer for its reader, and losing the
    workflow over it would replace an actionable sentence with a Temporal failure
    that names the wrong layer.
    """
    area = StagingArea(settings.clones_dir, REVIEW_MATERIAL_AREA)
    repo_dir = area.path(project_id, repo_id)
    if area.contain(repo_dir) is None:
        return _refused(
            f"{repo_dir} lies outside the review material area ({area.root})",
        )
    unreadable = tree_unreadable_reason(repo_dir)
    if unreadable:
        # Asked of the FILESYSTEM before git, which cannot keep "there is no
        # repository here" and "that commit is not in this history" apart.
        return _refused(
            f"the review clone is not readable: {unreadable}. Root cause: the "
            f"material for this review was not staged before it was read. Next "
            f"step: this is a Council defect, not a repository or grant problem "
            f"— report the run id."
        )
    answer = await diff_hunks(repo_dir, base=base, head=head, files=files)
    if answer.unreadable_reason:
        return _refused(
            f"git could not read the material of {base}..{head} in the review "
            f"clone: {answer.unreadable_reason}"
        )
    page = page_of_hunks(files, answer.hunks, cap=REVIEW_HUNKS_ANSWER_CAP_BYTES)
    logger.info(
        "review hunks %s/%s %s..%s: %d hunk(s) over %d file(s); %s; %d file(s) too large",
        project_id, repo_id, base[:12], head[:12], len(page.hunks), len(files),
        f"stopped at file {page.unread_from}" if page.unread_from else "whole",
        len(page.too_large),
    )
    return page


def page_of_hunks(
    files: Sequence[ChangedFile], hunks: Sequence[DiffHunk], *, cap: int,
) -> ReviewHunksMeasurement:
    """The hunks of *files*, in their order, as far as an answer of *cap* bytes carries them.

    Weighed the way Temporal will carry the answer (`temporal_wire.wire_bytes`), file by file:
    a file is carried whole or not at all, because half a file's hunks would place a finding on
    the half that arrived and call the rest of the file clean. Where the next file no longer
    fits, the answer stops and says so (``unread_from``); a file that would not fit even an
    empty answer is named with its weight (``too_large``) and skipped, so every page makes
    progress and a caller that asks again from where it stopped always reaches the end.

    A file with no hunks — a binary change, a pure rename — costs nothing and is not a stop.
    The weight of the answer's own frame is counted before the first file, so the frame can
    never be what crosses the cap.
    """
    by_path: dict[str, list[DiffHunk]] = {}
    for hunk in hunks:
        by_path.setdefault(hunk.file_path, []).append(hunk)
    frame = wire_bytes(ReviewHunksMeasurement(unread_from=len(files)))
    carried: list[DiffHunk] = []
    too_large: dict[str, int] = {}
    used = frame
    for index, file in enumerate(files):
        mine = by_path.get(file.path, [])
        if not mine:
            continue
        weight = wire_bytes(mine)
        if frame + weight > cap:
            too_large[file.path] = weight
            continue
        if used + weight > cap:
            return ReviewHunksMeasurement(
                hunks=carried, unread_from=index, too_large=too_large,
            )
        carried.extend(mine)
        used += weight
    return ReviewHunksMeasurement(hunks=carried, too_large=too_large)


def _refused(reason: str) -> ReviewHunksMeasurement:
    """Material that was not read, saying why.

    No ends are echoed, unlike the sibling's refusal. There the ends may have
    been RESOLVED by the workflow, so a caller cannot always name the range its
    answer is about; here the caller sent the ends it already signed the run
    with, and repeating them back would be an agreement with itself.
    """
    logger.warning("review hunks not read: %s", reason)
    return ReviewHunksMeasurement(reason=reason)


#: What a workflow must give this activity as `start_to_close_timeout`.
#:
#: Derived from the bound the git call carries itself, never a second literal —
#: a Temporal cap at or below it kills the diff mid-read and reports a timeout
#: naming Temporal rather than the repository.
#:
#: Deliberately NOT named `*_BUDGET_S`: that suffix is the roster key of
#: `test_activity_budget_deadlines.py`, which then asserts the carrier opens a
#: gRPC stub through `deadline_for_budget` of the same constant. This activity
#: opens no stub — it spends its allowance on git. Precedent:
#: `MEASURE_REVIEW_CHANGE_START_TO_CLOSE_SECONDS`.
MEASURE_REVIEW_HUNKS_START_TO_CLOSE_SECONDS = GIT_TIMEOUT_SECONDS + 30


__all__ = [
    "MEASURE_REVIEW_HUNKS_START_TO_CLOSE_SECONDS",
    "measure_review_hunks",
    "page_of_hunks",
]
