"""The five activities of the MR-review sweep, at the seams a fake cannot invent.

Every assertion here is chosen so the BROKEN version answers differently:

* the head is read from `head_sha` — pinned on a merge request whose
  `merge_commit_sha` carries a DIFFERENT value, so reading the wrong field
  cannot pass;
* "we could not ask" and "there are none" are pinned as two different outputs of
  the same activity, because they are one output in the defect this sweep exists
  not to repeat.

The sweep names no reviewer since ADR-165 — the project's setting decides, read by
review-service — and `ReviewBranchRequest` has no field to name one with
(`tests/unit/test_contracts/test_one_model_signs_every_review.py`).

**What these tests do NOT do.** They never reach a real forge, review-service or
state-service. What is pinned is what this module puts ON the wire and what it
makes of what comes back — never that the peers behave as the fakes do.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    ForgeMergeRequest,
    ListOpenMRsResponse,
)
from ai_council_proto.ai_council.review.v1 import (
    ReviewNotStarted,
    ReviewRunHandle,
    ReviewRunState,
)
from ai_council_proto.ai_council.state.v1 import (
    ListMrReviewWatermarksResponse,
    ListProjectsForMrWatchResponse,
    MrReviewWatermark,
    Repository,
    WatchedProject,
)
from orchestrator_service.activities.mr_review_sweep import (
    RepoToSweep,
    dispatch_mr_review,
    list_mr_review_watermarks,
    list_open_mrs_for_repo,
    list_projects_for_mr_watch,
)

_MODULE = "orchestrator_service.activities.mr_review_sweep"

_A_REPO = RepoToSweep(repo_id="r1", provider="gitlab", provider_repo_id="9")


def _stub(
    method: str, response_or_exc: object,
) -> tuple[AbstractContextManager[Any], AsyncMock]:
    """Patch `create_stub` in the module under test with one scripted method."""
    mock_stub = AsyncMock()
    target = getattr(mock_stub, method)
    if isinstance(response_or_exc, BaseException):
        target.side_effect = response_or_exc
    else:
        target.return_value = response_or_exc
    return (
        patch(f"{_MODULE}.create_stub", return_value=(mock_stub, MagicMock())),
        mock_stub,
    )


@pytest.mark.asyncio
async def test_the_head_the_sweep_compares_is_the_branch_tip_not_the_merge_commit() -> None:
    """`head_sha` and `merge_commit_sha` are two fields, and only one answers.

    The discriminating input is a merge request where they DIFFER. On an open
    merge request `merge_commit_sha` is empty by construction — which is exactly
    the population this sweep watches — so a version reading the wrong field
    would produce an empty head on every real row, be counted as
    `mrs_without_a_head`, and never review anything. The two versions are
    indistinguishable on any fixture that leaves the second field unset.
    """
    patcher, _ = _stub("list_open_m_rs", ListOpenMRsResponse(mrs=[
        ForgeMergeRequest(
            provider_mr_id="88",
            number=12,
            source_branch="feat/thing",
            head_sha="323c55a7",
            merge_commit_sha="3f900b9d",
            created_at=Timestamp(seconds=1_788_000_000),
            web_url="https://forge/mr/12",
        ),
    ]))
    with patcher:
        result = await list_open_mrs_for_repo("owner-1", _A_REPO)

    assert result.error == ""
    assert len(result.mrs) == 1
    assert result.mrs[0].head_sha == "323c55a7", (
        "the sweep must compare against the branch tip. `merge_commit_sha` "
        "appears only AFTER a merge and is empty for every open merge request, "
        "so reading it would leave this sweep permanently unable to review one."
    )
    assert result.mrs[0].source_branch == "feat/thing"
    assert result.mrs[0].created_at == 1_788_000_000


@pytest.mark.asyncio
async def test_the_line_and_the_fork_travel_as_the_forge_service_sent_them() -> None:
    """ADR-181: the workflow picks the line a merge request is reviewed on from these two
    fields, so an activity that dropped either would send a fork's review to its source
    branch's name — the defect the line exists to remove. Pinned on a fork opened from `main`,
    where the source branch names the target's OWN base line."""
    patcher, _ = _stub("list_open_m_rs", ListOpenMRsResponse(mrs=[
        ForgeMergeRequest(
            provider_mr_id="52892", number=52892, source_branch="main", head_sha="6780fd45",
            source_is_fork=True, head_ref="refs/pull/52892/head", line="pull/52892",
        ),
    ]))
    with patcher:
        result = await list_open_mrs_for_repo("owner-1", _A_REPO)

    [mr] = result.mrs
    assert (mr.line, mr.source_is_fork, mr.source_branch) == ("pull/52892", True, "main")


@pytest.mark.asyncio
async def test_a_forge_that_could_not_be_asked_is_not_a_repository_with_no_merge_requests() -> None:
    """Two facts, two outputs — pinned side by side so they cannot converge.

    `branch_sync_run` filed 196 of ~200 project-state rows in its error channel;
    this is the same seam pointing the other way. A version that swallowed the
    failure into an empty list would satisfy the first assertion below and fail
    the second, which is why both run in one test.
    """
    patcher, _ = _stub("list_open_m_rs", RuntimeError("401 token expired"))
    with patcher:
        broken = await list_open_mrs_for_repo("owner-1", _A_REPO)

    patcher, _ = _stub("list_open_m_rs", ListOpenMRsResponse(mrs=[]))
    with patcher:
        quiet = await list_open_mrs_for_repo("owner-1", _A_REPO)

    assert broken.mrs == []
    assert quiet.mrs == []
    assert "401 token expired" in broken.error
    assert quiet.error == "", (
        "an empty answer from a forge that ANSWERED must carry no cause — "
        "otherwise every quiet repository reads as a failure and the operator "
        "surface opens on false alarms"
    )


@pytest.mark.asyncio
async def test_a_project_with_no_owner_says_so_rather_than_reporting_none() -> None:
    """No owner means no credential, which is not the same as no merge requests.

    Answered without calling the forge at all — there is nothing to ask under.
    """
    with patch(f"{_MODULE}.create_stub") as create_stub:
        result = await list_open_mrs_for_repo("", _A_REPO)
    create_stub.assert_not_called()
    assert result.mrs == []
    assert "no owner" in result.error
    assert "Next step" in result.error, (
        "the cause reaches a person through the sweep's output, so it must say "
        "who fixes it — see the user-visible-failure convention"
    )


@pytest.mark.asyncio
async def test_the_dispatch_names_the_head_the_sweep_will_record() -> None:
    """The head goes on the wire, because the watermark written after this call claims it.

    `ReviewBranch` reviews a line at the commit Council analysed last; the sweep
    records the head the FORGE reported. Only the doer can compare the two, and
    only if it is told which head is meant — without it, a push the branch pass
    has not read yet is recorded as reviewed after a run over the commit before it.
    A head that is not the fakes' default, so a constant on the wire fails.
    """
    patcher, stub = _stub("review_branch", ReviewRunHandle(
        run_id="abc123", state=ReviewRunState.RUNNING,
    ))
    with patcher:
        await dispatch_mr_review("p1", "r1", "feat/thing", "b" * 40)

    assert stub.review_branch.await_args.args[0].head_sha == "b" * 40


@pytest.mark.asyncio
async def test_a_refusal_never_comes_back_wearing_a_run_id() -> None:
    """`unavailable_reason` non-empty means no run exists to poll.

    The proto states the two fields are exclusive. If this activity kept the
    (empty) id and dropped the reason, the workflow would stamp a watermark for
    a review nobody started — and that head is then never reviewed again.

    The reason lands in `refused`, never in `error`. This is where the delivery
    verdict is MINTED, and it is the only place that can mint it honestly:
    reaching this branch is itself the proof that the call completed and the
    service gave an answer of its own. The workflow one layer up is handed a
    `DispatchResult` by a fake, so it cannot tell the two apart on its own — a
    version of this activity that wrote the reason into `error` passed every
    workflow test unchanged. That is what this assertion exists to stop, and its
    control is the outage test directly below: same "nothing ran", opposite
    field.
    """
    patcher, _ = _stub("review_branch", ReviewRunHandle(
        run_id="",
        state=ReviewRunState.FAILED,
        unavailable_reason="the graph has never seen this branch",
    ))
    with patcher:
        result = await dispatch_mr_review("p1", "r1", "feat/gone")

    assert result.run_id == ""
    assert result.refused == "the graph has never seen this branch"
    assert result.error == "", (
        "the service ANSWERED — folding its refusal into the failure channel "
        "makes a branch nobody has analysed, which is refused on every tick "
        "forever, read exactly like one minute of runner downtime"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("not_started", "awaiting"), [
    pytest.param(ReviewNotStarted.LINE_NOT_ANALYSED, True, id="nobody-analysed-it-yet"),
    pytest.param(ReviewNotStarted.LINE_UNKNOWN, False, id="the-graph-never-saw-it"),
    pytest.param(ReviewNotStarted.UNSPECIFIED, False, id="an-older-review-service"),
])
async def test_a_line_waiting_for_its_analysis_is_told_apart_by_the_value(
    not_started: ReviewNotStarted, awaiting: bool,
) -> None:
    """ADR-146: the branch nobody analysed is refused TODAY and reviewable once its
    analysis lands — it was ordered with the refusal — so the sweep must file it
    apart from a refusal that needs a person. The distinction is read off the
    VALUE the doer minted, never off its sentence, and an older review-service
    that sends no value is a plain refusal, not a guess."""
    patcher, _ = _stub("review_branch", ReviewRunHandle(
        run_id="", state=ReviewRunState.FAILED,
        unavailable_reason="this line has not been analysed yet ...",
        not_started=not_started,
    ))
    with patcher:
        result = await dispatch_mr_review("p1", "r1", "feat/new")

    assert result.refused, "either way the doer answered, and its words travel"
    assert result.awaiting_analysis is awaiting
    assert result.run_id == "" and result.error == ""


@pytest.mark.asyncio
async def test_a_review_service_outage_is_one_lines_failure_not_the_sweeps() -> None:
    """The other half of the split: we could not TELL, so nothing is proven.

    Control for the refusal test above. Both produce a result with no run id;
    only this one is transient, and only the field distinguishes them.
    """
    patcher, _ = _stub("review_branch", ConnectionError("review-service unreachable"))
    with patcher:
        result = await dispatch_mr_review("p1", "r1", "feat/thing")
    assert result.run_id == ""
    assert "unreachable" in result.error
    assert result.refused == "", (
        "a call that never completed proves nothing about the doer's opinion "
        "of this line; claiming a refusal here would tell an operator to go "
        "analyse a branch when the review service was simply down"
    )


@pytest.mark.asyncio
async def test_the_watched_projects_arrive_with_the_window_and_the_owner() -> None:
    """Both fields the sweep cannot work without, read off the real message.

    A `WatchedProject` decoded without `owner_id` would fall into the
    no-credential branch on every tick; without `mr_watch_enabled_at` the first
    tick after enabling would dispatch a review for every merge request the
    repository has ever had open.
    """
    patcher, _ = _stub("list_projects_for_mr_watch", ListProjectsForMrWatchResponse(
        projects=[WatchedProject(
            project_id="p1",
            name="thing",
            owner_id="u1",
            mr_watch_enabled_at=1_788_000_000,
            repositories=[Repository(
                id="r1", provider="gitlab", provider_repo_id="9", name="main-repo",
            )],
        )],
    ))
    with patcher:
        projects = await list_projects_for_mr_watch()

    assert len(projects) == 1
    assert projects[0].owner_id == "u1"
    assert projects[0].mr_watch_enabled_at == 1_788_000_000
    assert projects[0].repositories[0].repo_id == "r1", (
        "the repository's own id, not the forge's — the watermark's key is ours"
    )
    assert projects[0].repositories[0].provider_repo_id == "9"


@pytest.mark.asyncio
async def test_a_watermark_names_the_merge_request_by_the_forges_own_id() -> None:
    """`provider_mr_id`, never `number`.

    The pair (our repository, the forge's id) is what survives a rename or a
    transfer; the number is display and a provider may reassign it.
    """
    patcher, _ = _stub("list_mr_review_watermarks", ListMrReviewWatermarksResponse(
        watermarks=[MrReviewWatermark(
            repo_id="r1", provider_mr_id="88", reviewed_head_sha="deadbeef",
        )],
    ))
    with patcher:
        marks = await list_mr_review_watermarks("p1")

    assert [(m.repo_id, m.provider_mr_id, m.reviewed_head_sha) for m in marks] == [
        ("r1", "88", "deadbeef"),
    ]
