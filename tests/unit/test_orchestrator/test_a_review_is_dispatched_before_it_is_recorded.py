"""`MrReviewSweepWorkflow`: the order of two writes, and six reasons kept apart.

Time-skipping environment, fakes registered under the REAL activities' own
registered names — read off the activities rather than retyped, so a rename
breaks this file instead of leaving fakes that stand in for activities nobody
registers any more.

**What these tests do NOT do.** They never reach a forge, a review-service or a
database: what each activity puts on the wire is pinned separately, against the
proto messages, in
`test_the_mr_sweep_asks_the_forge_for_the_head_it_compares.py`. What is pinned
HERE is only what the workflow layer decides — which merge requests are passed
over and why, in what order the two writes happen, and that a failure in one
project or one repository does not take the tick with it.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import fields
from typing import Any

import pytest
from orchestrator_service.activities import mr_review_sweep as acts
from orchestrator_service.workflows.mr_review_sweep import (
    PER_MR_BUCKET,
    MrReviewSweepInput,
    MrReviewSweepOutput,
    MrReviewSweepWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-mr-review-sweep"


def _name(fn: object) -> str:
    """The name the workflow actually asks for, taken from the activity."""
    return getattr(fn, "__temporal_activity_definition").name  # noqa: B009


# What the fakes answer with, and the journal of what they were asked.
_world: dict[str, Any] = {}


def _reset() -> None:
    _world.clear()
    _world.update(
        projects=[],
        watermarks={},          # project_id -> list[MrWatermark]
        open_mrs={},            # repo_id -> OpenMrsResult
        dispatch={},            # branch -> DispatchResult
        journal=[],             # ordered record of every call
    )


@pytest.fixture(autouse=True)
def _fresh_world() -> None:
    _reset()


@activity.defn(name=_name(acts.list_projects_for_mr_watch))
async def fake_list_projects() -> list[acts.WatchedProjectToSweep]:
    _world["journal"].append(("list_projects",))
    return _world["projects"]


@activity.defn(name=_name(acts.list_mr_review_watermarks))
async def fake_watermarks(project_id: str) -> list[acts.MrWatermark]:
    _world["journal"].append(("watermarks", project_id))
    return _world["watermarks"].get(project_id, [])


@activity.defn(name=_name(acts.list_open_mrs_for_repo))
async def fake_open_mrs(
    owner_id: str, repo: acts.RepoToSweep,
) -> acts.OpenMrsResult:
    _world["journal"].append(("open_mrs", owner_id, repo.repo_id))
    return _world["open_mrs"].get(
        repo.repo_id, acts.OpenMrsResult(repo_id=repo.repo_id),
    )


@activity.defn(name=_name(acts.dispatch_mr_review))
async def fake_dispatch(
    project_id: str, repo_id: str, branch: str, head_sha: str,
) -> acts.DispatchResult:
    _world["journal"].append(("dispatch", repo_id, branch, head_sha))
    return _world["dispatch"].get(branch, acts.DispatchResult(run_id="run-" + branch))


@activity.defn(name=_name(acts.stamp_mr_review_dispatched))
async def fake_stamp(
    project_id: str,
    repo_id: str,
    provider_mr_id: str,
    reviewed_head_sha: str,
    review_run_id: str,
) -> bool:
    _world["journal"].append(("stamp", repo_id, provider_mr_id, reviewed_head_sha))
    return True


@activity.defn(name=_name(acts.record_mr_sweep))
async def fake_record(record: acts.MrSweepRecord) -> bool:
    # Registered so these runs take the road production takes. Without it every tick
    # here would end each project in "the record was not written", and the tests above
    # would pass while exercising the failure path instead of the ordinary one.
    _world["journal"].append(("record", record.project_id))
    return True


@activity.defn(name=_name(acts.list_open_review_requests))
async def fake_list_requests(limit: int) -> acts.OpenReviewRequestsPage:
    # Registered for the same reason as the record: nobody left a review request in these
    # ticks, and an unregistered activity would end each one in "could not be read" instead.
    # Not journalled — the order these tests pin is the merge requests'.
    del limit
    return acts.OpenReviewRequestsPage()


@activity.defn(name=_name(acts.settle_review_request))
async def fake_settle(settlement: acts.RequestSettlement) -> bool:
    del settlement
    return True


async def _run(env: WorkflowEnvironment) -> MrReviewSweepOutput:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[MrReviewSweepWorkflow],
        activities=[
            fake_list_projects,
            fake_watermarks,
            fake_open_mrs,
            fake_dispatch,
            fake_stamp,
            fake_record,
            fake_list_requests,
            fake_settle,
        ],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        return await env.client.execute_workflow(
            MrReviewSweepWorkflow.run,
            MrReviewSweepInput(),
            id="test-mr-review-sweep-run",
            task_queue=QUEUE,
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _project(
    *,
    enabled_at: int = 1_000,
    owner: str = "u1",
    repos: list[str] | None = None,
    providers: dict[str, str] | None = None,
) -> acts.WatchedProjectToSweep:
    return acts.WatchedProjectToSweep(
        project_id="p1",
        name="thing",
        owner_id=owner,
        mr_watch_enabled_at=enabled_at,
        repositories=[
            acts.RepoToSweep(
                repo_id=r,
                provider=(providers or {}).get(r, "gitlab"),
                provider_repo_id="9",
            )
            for r in (repos or ["r1"])
        ],
    )


def _mr(
    mr_id: str, *, head: str = "h1", created: int = 2_000, branch: str = "",
) -> acts.OpenMr:
    return acts.OpenMr(
        provider_mr_id=mr_id,
        number=int(mr_id),
        source_branch=branch or f"feat/{mr_id}",
        head_sha=head,
        created_at=created,
    )


@pytest.mark.asyncio
async def test_a_review_is_dispatched_before_it_is_recorded() -> None:
    """The order of the two writes IS the protection, so it is pinned as order.

        dispatch, then stamp   a crash between them re-dispatches next tick —
                               wasteful, self-correcting, safe
        stamp, then dispatch   this head is NEVER reviewed, silently

    Asserted on the journal of calls rather than on the source text: a version
    that read the ordering into a variable at the top and wrote it later would
    satisfy a textual check and lose the review all the same.
    """
    _world["projects"] = [_project()]
    _world["open_mrs"] = {"r1": acts.OpenMrsResult(repo_id="r1", mrs=[_mr("88")])}

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert out.reviews_dispatched == 1
    kinds = [c[0] for c in _world["journal"]]
    assert kinds.index("dispatch") < kinds.index("stamp"), (
        f"journal was {_world['journal']}. A watermark written before the "
        f"dispatch marks a head as reviewed that nothing reviewed."
    )
    assert ("stamp", "r1", "88", "h1") in _world["journal"]


@pytest.mark.asyncio
async def test_the_head_asked_for_is_the_head_recorded() -> None:
    """The dispatch names the head the watermark will claim.

    review-service reviews a line at the commit Council analysed last, and the
    watermark records the head the FORGE reported. Unless the dispatch carries
    that head, nobody compares the two: a push the branch pass has not read yet
    is recorded as reviewed after a run over the commit before it, and a
    recorded head is never retried. Pinned on a head that is not the fakes'
    default, so a workflow passing any constant fails here.
    """
    _world["projects"] = [_project()]
    _world["open_mrs"] = {
        "r1": acts.OpenMrsResult(repo_id="r1", mrs=[_mr("88", head="b" * 40)]),
    }

    async with await WorkflowEnvironment.start_time_skipping() as env:
        await _run(env)

    assert ("dispatch", "r1", "feat/88", "b" * 40) in _world["journal"], (
        f"journal was {_world['journal']}. The head the sweep compares must "
        f"travel with the dispatch, or the stamp below claims a head no review "
        f"was asked about."
    )
    assert ("stamp", "r1", "88", "b" * 40) in _world["journal"]


@pytest.mark.asyncio
async def test_a_dispatch_that_failed_records_no_watermark() -> None:
    """The discriminating input, and the one that makes the ordering matter.

    A stamped failure is permanent: the next tick sees the head as reviewed and
    never tries again. So the failure must leave NO row — the sweep retries by
    finding nothing rather than by remembering to.
    """
    _world["projects"] = [_project()]
    _world["open_mrs"] = {"r1": acts.OpenMrsResult(repo_id="r1", mrs=[_mr("88")])}
    _world["dispatch"] = {
        "feat/88": acts.DispatchResult(error="this deployment has no runner"),
    }

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert out.reviews_dispatched == 0
    assert out.dispatch_failures == 1
    assert out.dispatch_causes == ["r1#88: this deployment has no runner"]
    assert not any(c[0] == "stamp" for c in _world["journal"]), (
        "a watermark was written for a review that never started"
    )


@pytest.mark.asyncio
async def test_a_line_the_doer_refused_is_not_a_dispatch_that_broke() -> None:
    """The doer's own negative and a call that never completed are two facts.

    Measured live 2026-09-11: the one branch with an open merge request on this
    deployment has `tip_sha` and no `overlay_base_sha` — the base comes from the
    branch OVERLAY, which appears after an analysis, and 24 of 74 branches carry
    one. `ReviewBranch` refuses such a line by name, so the sweep dispatches for
    it every 300 s and is refused every 300 s.

    Folded into one counter, that permanent state reads exactly like a transient
    breakage, and an operator watching `dispatch_causes` cannot tell "this line
    is not ready" from "the runner was down for a minute". The project's own rule
    on delivery verdicts requires the split: only a PROVEN negative from the doer
    is stable; everything else is unknown.

    Neither stamps a watermark — that half is unchanged and asserted here too,
    because a refusal recorded as reviewed would never be retried.
    """
    _world["projects"] = [_project()]
    _world["open_mrs"] = {"r1": acts.OpenMrsResult(repo_id="r1", mrs=[_mr("88")])}
    _world["dispatch"] = {
        "feat/88": acts.DispatchResult(
            refused="this line has no overlay yet, so its base is unknown",
        ),
    }

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert out.reviews_dispatched == 0
    assert out.dispatch_refused == 1
    assert out.refusal_causes == [
        "r1#88: this line has no overlay yet, so its base is unknown",
    ]
    # The control that makes the split real rather than a second name for one
    # thing: a refusal must NOT land in the breakage counter.
    assert out.dispatch_failures == 0
    assert out.dispatch_causes == []
    assert not any(c[0] == "stamp" for c in _world["journal"]), (
        "a watermark was written for a review the doer refused to start"
    )


@pytest.mark.asyncio
async def test_a_line_nobody_analysed_waits_rather_than_counting_as_refused() -> None:
    """ADR-146. The branch with an open merge request that nobody has analysed is
    refused by `ReviewBranch` — and its analysis is ORDERED with the refusal, so a
    later tick reviews it. Filed under `dispatch_refused`, it read as a line that
    needs a person, forever; it needs only the next overlay sweep.

    Still no watermark: the head was not reviewed, and a head recorded as reviewed
    is never retried — the same property as every other refusal."""
    _world["projects"] = [_project()]
    _world["open_mrs"] = {"r1": acts.OpenMrsResult(repo_id="r1", mrs=[_mr("88")])}
    _world["dispatch"] = {
        "feat/88": acts.DispatchResult(
            refused="this line has not been analysed yet; its analysis has been ordered",
            awaiting_analysis=True,
        ),
    }

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert out.mrs_awaiting_analysis == 1
    assert out.awaiting_analysis_causes == [
        "r1#88: this line has not been analysed yet; its analysis has been ordered",
    ]
    # The control: the waiting line must not ALSO be a refusal, or the operator
    # reads two different states for one merge request.
    assert out.dispatch_refused == 0
    assert out.refusal_causes == []
    assert not any(c[0] == "stamp" for c in _world["journal"]), (
        "a watermark was written for a head nobody reviewed"
    )


@pytest.mark.asyncio
async def test_a_repository_that_could_not_be_asked_is_not_a_quiet_one() -> None:
    """Two inputs, two different outputs — the whole point of the split.

    Both repositories contribute zero merge requests. A version that folded the
    failure into "nothing here" would make the two outputs IDENTICAL, which is
    what the second half asserts is impossible.
    """
    _world["projects"] = [_project(repos=["r1", "r2"])]
    _world["open_mrs"] = {
        "r1": acts.OpenMrsResult(repo_id="r1", error="401 token expired"),
        "r2": acts.OpenMrsResult(repo_id="r2", mrs=[]),
    }

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert out.open_mrs_seen == 0
    assert out.repositories_read == 1
    assert out.repositories_unreadable == 1
    assert out.unreadable_causes == ["r1: 401 token expired"]


@pytest.mark.asyncio
async def test_every_open_merge_request_lands_in_exactly_one_bucket() -> None:
    """The arithmetic, AND a positive control that it is not vacuous.

    One population exercising every outcome at once. The identity alone would
    hold on a population that exercises one bucket, so each bucket is also
    asserted non-zero: an outcome silently absorbed into a neighbour changes one
    of those, not the sum.

    The bucket set is DERIVED from the output dataclass, never listed here. A
    list in a test file is a second registry, and the author who adds a seventh
    outcome is exactly the author who does not open this file — the sum would
    then keep adding up while one reason quietly vanished into another. Deriving
    it inverts that: a new bucket with no population to feed it fails the
    non-vacuity control by NAME, which is a message that says what to do.
    """
    _world["projects"] = [_project(enabled_at=1_000)]
    _world["watermarks"] = {"p1": [
        acts.MrWatermark(repo_id="r1", provider_mr_id="4", reviewed_head_sha="same"),
    ]}
    _world["open_mrs"] = {"r1": acts.OpenMrsResult(repo_id="r1", mrs=[
        _mr("1", created=500),                    # opened before watching began
        _mr("2", head=""),                        # the forge reported no head
        _mr("3", head="new"),                     # dispatched
        _mr("4", head="same"),                    # already at the reviewed head
        _mr("5", head="also-new"),                # the dispatch CALL broke
        _mr("6", head="fresh"),                   # the doer refused the line
        _mr("7", head="unanalysed"),              # waiting for its analysis
    ])}
    _world["dispatch"] = {
        "feat/5": acts.DispatchResult(error="branch is unknown"),
        "feat/6": acts.DispatchResult(refused="the graph has never seen this branch"),
        "feat/7": acts.DispatchResult(
            refused="not analysed yet; ordered", awaiting_analysis=True,
        ),
    }

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    buckets = {
        f.name: getattr(out, f.name)
        for f in fields(out)
        if f.metadata.get(PER_MR_BUCKET)
    }
    assert out.open_mrs_seen == 7  # noqa: PLR2004
    assert sum(buckets.values()) == out.open_mrs_seen, (
        f"a merge request fell through every count, or was counted twice: "
        f"{buckets} against {out.open_mrs_seen} seen"
    )
    empty = [name for name, n in buckets.items() if n == 0]
    assert not empty, (
        f"the arithmetic above holds vacuously for {empty}: this population no "
        f"longer exercises every outcome, so the identity proves less than it "
        f"appears to"
    )


@pytest.mark.asyncio
async def test_a_merge_request_with_no_creation_time_is_not_ruled_out_by_the_window() -> None:
    """The window is a bound on cost, not a filter to fail closed on.

    A forge that reports no creation time would otherwise have EVERY one of its
    merge requests read as older than the switch and silently never reviewed —
    a feature that is on, accepted, and does nothing.
    """
    _world["projects"] = [_project(enabled_at=1_000)]
    _world["open_mrs"] = {"r1": acts.OpenMrsResult(repo_id="r1", mrs=[
        _mr("7", created=0),
    ])}

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert out.mrs_before_watch_started == 0
    assert out.reviews_dispatched == 1


@pytest.mark.asyncio
async def test_a_project_with_no_watched_merge_requests_costs_nothing() -> None:
    """The self-gate, which is why this schedule needs no enable flag.

    On a deployment where nobody turned watching on, the tick lists zero
    projects and asks no forge anything — so an `..._ENABLED=false` would
    protect nothing and could only produce a switch a person flips in the UI
    that silently does nothing.
    """
    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert out.projects_considered == 0
    assert _world["journal"] == [("list_projects",)]


@pytest.mark.asyncio
async def test_a_repository_with_no_forge_is_not_a_repository_that_failed() -> None:
    """`provider="local"` cannot hold a merge request, and that is project state.

    The discriminating input is a project carrying BOTH kinds. Filing the local
    one as unreadable would produce the shape that made 196 of ~200 of
    `branch_sync_run`'s error rows false alarms — an operator surface opening on
    a list of failures that are really configuration.

    The forge must also not be ASKED about it: a provider nobody can serve turns
    into a per-tick error somewhere downstream, and the absence of the call is
    what proves the branch was taken rather than merely counted.
    """
    _world["projects"] = [_project(
        repos=["r-local", "r-forge"], providers={"r-local": "local"},
    )]
    _world["open_mrs"] = {
        "r-forge": acts.OpenMrsResult(repo_id="r-forge", mrs=[_mr("88")]),
    }

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert out.repositories_without_a_forge == 1
    assert out.repositories_unreadable == 0, (
        "a local repository has no forge to fail — counting it as a failed read "
        "puts project state in the channel meant for failures"
    )
    assert out.repositories_read == 1
    assert out.unreadable_causes == []
    asked = [c[2] for c in _world["journal"] if c[0] == "open_mrs"]
    assert asked == ["r-forge"], (
        f"the forge was asked about {asked}; a provider with no forge behind it "
        f"must not be asked at all"
    )
    assert out.reviews_dispatched == 1


def _from_a_fork(mr_id: str, *, line: str, branch: str = "main") -> acts.OpenMr:
    """A merge request opened from a fork, as the listing activity hands it over (ADR-181)."""
    return acts.OpenMr(
        provider_mr_id=mr_id, number=int(mr_id), source_branch=branch, head_sha="h" + mr_id,
        created_at=2_000, line=line, source_is_fork=True,
    )


@pytest.mark.asyncio
async def test_a_merge_request_from_a_fork_is_reviewed_on_its_own_line() -> None:
    """#52892 and #53203 were both opened from a fork's ``main``: sent by their source branch,
    both would have asked for a review of the target's OWN main (ADR-181)."""
    _world["projects"] = [_project()]
    _world["open_mrs"] = {"r1": acts.OpenMrsResult(repo_id="r1", mrs=[
        _from_a_fork("52892", line="pull/52892"),
        _from_a_fork("53203", line="pull/53203"),
        _mr("7", branch="feat/own"),
    ])}

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    asked = {c[2] for c in _world["journal"] if c[0] == "dispatch"}
    assert asked == {"pull/52892", "pull/53203", "feat/own"}
    assert out.reviews_dispatched == 3


@pytest.mark.asyncio
async def test_a_fork_with_no_line_is_not_sent_under_its_branch_name() -> None:
    """No line means the forge named no head this repository holds: the merge request is
    counted with those whose head is unknown, never reviewed as the fork's `main`."""
    _world["projects"] = [_project()]
    _world["open_mrs"] = {"r1": acts.OpenMrsResult(repo_id="r1", mrs=[
        _from_a_fork("9", line=""),
    ])}

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert [c for c in _world["journal"] if c[0] == "dispatch"] == []
    assert out.mrs_without_a_head == 1


@pytest.mark.asyncio
async def test_a_listing_older_than_the_line_field_is_reviewed_on_the_source_branch() -> None:
    """A history recorded before ADR-181 decodes ``line`` empty and ``source_is_fork`` false —
    and its merge requests were all reviewed on their source branch, which is what it gets."""
    _world["projects"] = [_project()]
    _world["open_mrs"] = {"r1": acts.OpenMrsResult(repo_id="r1", mrs=[_mr("5")])}

    async with await WorkflowEnvironment.start_time_skipping() as env:
        await _run(env)

    assert ("dispatch", "r1", "feat/5", "h1") in _world["journal"]
