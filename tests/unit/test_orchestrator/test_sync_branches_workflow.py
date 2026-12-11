"""``SyncBranchesWorkflow`` — the on-demand sweep (ADR-061, B1.5.b).

Run against a real time-skipping Temporal environment with fake activities
registered under the real names, like the other workflow tests here. The
activities themselves are proven in ``test_sync_branches.py``; what is left is
what the workflow decides — that the repository set is resolved as part of the
run, and that "nothing to sweep" comes back as words rather than as zeros.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from ai_council_shared.analysis_contract import (
    ANALYSIS_WORKER_QUEUE,
    BranchOverlayInput,
)
from orchestrator_service.activities.branch_sync_runs import BranchSyncRunReport
from orchestrator_service.activities.sync_branches import (
    BranchRefsRefresh,
    BranchSyncResult,
    OverlayPlan,
    OverlayPlanning,
    OverlaySkip,
    ReposToSync,
    RepoToSync,
    StaleOverlaySpec,
    overlay_no_room,
)
from orchestrator_service.workflow_ids import branch_sync_workflow_id
from orchestrator_service.workflows.sync_branches import (
    SyncBranchesInput,
    SyncBranchesWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

QUEUE = "test-sync-branches"

PID = "11111111-1111-1111-1111-111111111111"
REPO_A = "aaaaaaaa-0000-0000-0000-000000000000"

_resolved: list[ReposToSync] = []
_resolve_calls: list[tuple[str, str]] = []
_refresh_calls: list[tuple[str, str]] = []
_sweep_calls: list[tuple[str, list[Any], Any, str]] = []
#: Overrides what the sweep answers, so a test can hand it stale overlays.
_sweep_result: list[BranchSyncResult] = []
#: Makes the sweep FAIL instead, the way a pass that outgrew its budget does.
_sweep_raises: list[BaseException] = []
#: The same for the steps around the sweep, each of which ends a pass just as finally.
_resolve_raises: list[BaseException] = []
_refresh_raises: list[BaseException] = []
_plan_raises: list[BaseException] = []
#: Makes a step TAKE this many seconds, for a test that cuts the step's allowance below it.
_sweep_delay_s: list[float] = []
#: What the sweep says in its heartbeat before it goes quiet — the details a real pass leaves
#: behind when Temporal stops it for silence.
_sweep_beats: list[str] = []
_refresh_delay_s: list[float] = []
#: Repositories the refresh reports it could not read from their forge (defect E).
_refresh_unread: list[str] = []


@activity.defn(name="resolve_repos_to_sync")
async def fake_resolve(project_id: str, requester_user_id: str) -> ReposToSync:
    _resolve_calls.append((project_id, requester_user_id))
    if _resolve_raises:
        raise _resolve_raises[0]
    return _resolved[0]


@activity.defn(name="sync_project_branches")
async def fake_sweep(
    project_id: str,
    repos: list[RepoToSync],
    known_parents: dict[str, str] | None,
    owner_user_id: str,
) -> BranchSyncResult:
    _sweep_calls.append((project_id, repos, known_parents, owner_user_id))
    for beat in _sweep_beats:
        activity.heartbeat(beat)
    if _sweep_delay_s:
        await asyncio.sleep(_sweep_delay_s[0])
    if _sweep_raises:
        raise _sweep_raises[0]
    if _sweep_result:
        return _sweep_result[0]
    return BranchSyncResult(
        repos_synced=len(repos), branches_upserted=7, edges_written=2,
    )


@pytest.fixture(autouse=True)
def _reset() -> None:
    _resolved.clear()
    _resolve_calls.clear()
    _sweep_calls.clear()
    _refresh_calls.clear()
    _overlay_jobs.clear()
    _sweep_result.clear()
    _sweep_raises.clear()
    _resolve_raises.clear()
    _refresh_raises.clear()
    _plan_raises.clear()
    _sweep_delay_s.clear()
    _sweep_beats.clear()
    _refresh_delay_s.clear()
    _refresh_unread.clear()
    _journalled.clear()
    _plan_skips.clear()
    _export_calls.clear()
    _export_raises.clear()


#: Every ``run_branch_overlay_analysis`` dispatch the recompute chain made.
_overlay_jobs: list[BranchOverlayInput] = []

#: Skips the planner declares, for the tests that assert what a declined order does.
_plan_skips: list[OverlaySkip] = []


def _plans_for(stale: list[StaleOverlaySpec]) -> list[OverlayPlan]:
    return [
        OverlayPlan(
            repo_id=s.repo_id, branch=s.branch,
            keep=["api/a.py", "api/b.py"], rescan=["api/a.py"],
            tip="tip-9", base_branch="main", base_tip="base-4",
        )
        for s in stale
    ]


@activity.defn(name="plan_overlay_recompute")
async def fake_plan(
    project_id: str, repos: list[RepoToSync], stale: list[StaleOverlaySpec],
) -> list[OverlayPlan]:
    """The pre-ADR-107 activity. Registered because an in-flight history replays onto it."""
    if _plan_raises:
        raise _plan_raises[0]
    return _plans_for(stale)


@activity.defn(name="plan_overlay_recompute_v2")
async def fake_plan_v2(
    project_id: str, repos: list[RepoToSync], stale: list[StaleOverlaySpec],
) -> OverlayPlanning:
    """The road a new pass takes. Returns the REAL result type, not a lookalike: a workflow
    that cannot decode an activity's result does not fail, it retries its task for ever."""
    if _plan_raises:
        raise _plan_raises[0]
    return OverlayPlanning(plans=_plans_for(stale), skipped=list(_plan_skips))


#: Every export attempt, and what the next one raises instead of exporting.
_export_calls: list[str] = []
_export_raises: list[BaseException] = []


@activity.defn(name="export_branch_tree")
async def fake_export(
    project_id: str, repos: list[RepoToSync], plan: OverlayPlan,
) -> str:
    _export_calls.append(plan.branch)
    if _export_raises:
        raise _export_raises[0]
    return f"/clones/exports/{plan.branch}"


@activity.defn(name="run_branch_overlay_analysis")
async def fake_overlay_analysis(job: BranchOverlayInput) -> dict[str, Any]:
    _overlay_jobs.append(job)
    return {"nodes": 0, "edges": 0}


@activity.defn(name="version_project_edges")
async def fake_version_edges(
    project_id: str, full_scope: bool, branch: str = "", repo_id: str = "",
) -> dict[str, Any]:
    return {"unchanged": 0, "scope": project_id, "branch": branch}


@activity.defn(name="cleanup_branch_export")
async def fake_cleanup(export_path: str) -> None:
    return None


#: Every journal row the pass wrote (audit AF-204).
_journalled: list[BranchSyncRunReport] = []


@activity.defn(name="record_branch_sync_run")
async def fake_record_run(report: BranchSyncRunReport) -> bool:
    _journalled.append(report)
    return True


@activity.defn(name="refresh_branch_refs")
async def fake_refresh(project_id: str, user_id: str) -> int:
    """The button answers "is the picture true NOW"; refs come first."""
    _refresh_calls.append((project_id, user_id))
    if _refresh_delay_s:
        await asyncio.sleep(_refresh_delay_s[0])
    if _refresh_raises:
        raise _refresh_raises[0]
    return 1


@activity.defn(name="refresh_branch_refs_v2")
async def fake_refresh_v2(project_id: str, user_id: str) -> BranchRefsRefresh:
    """What a pass started by today's code calls: the same refresh, naming what it could not
    read. Honours the same knobs as the legacy fake, so every test above drives either."""
    await fake_refresh(project_id, user_id)
    return BranchRefsRefresh(refreshed=1, unread=list(_refresh_unread))


async def _run(user_id: str = "", *, sandboxed: bool = True) -> BranchSyncResult:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[SyncBranchesWorkflow],
            activities=[
                fake_resolve, fake_sweep, fake_refresh, fake_refresh_v2,
                fake_plan, fake_plan_v2, fake_export, fake_version_edges,
                fake_cleanup, fake_record_run,
            ],
            # A test that cuts a step's allowance patches the workflow MODULE, and the sandbox
            # runs the workflow from its own fresh import of it, where the patch does not exist.
            workflow_runner=(
                SandboxedWorkflowRunner() if sandboxed else UnsandboxedWorkflowRunner()
            ),
        )
        # The overlay recompute is dispatched BY NAME onto analysis-worker's queue —
        # that separation is the whole reason its arguments are a wire format (AF-205),
        # so the test has to serve that queue rather than fold it into this one.
        analysis_worker = Worker(
            env.client,
            task_queue=ANALYSIS_WORKER_QUEUE,
            activities=[fake_overlay_analysis],
        )
        async with worker, analysis_worker:
            return await env.client.execute_workflow(
                SyncBranchesWorkflow.run,
                SyncBranchesInput(project_id=PID, user_id=user_id),
                id=branch_sync_workflow_id(PID),
                task_queue=QUEUE,
                execution_timeout=timedelta(seconds=30),
            )


@pytest.mark.asyncio
class TestTheSweep:
    async def test_it_resolves_then_sweeps(self) -> None:
        _resolved.append(
            ReposToSync(
                repos=[RepoToSync(name="api", repo_id=REPO_A)],
                owner_user_id="owner-1",
            ),
        )
        result = await _run(user_id="clicker-9")

        assert _resolve_calls == [(PID, "clicker-9")]
        assert result.branches_upserted == 7
        project_id, repos, _parents, owner = _sweep_calls[0]
        assert (project_id, owner) == (PID, "owner-1")
        assert [r.name for r in repos] == ["api"]

    async def test_nothing_to_sweep_comes_back_as_words(self) -> None:
        """Zeros everywhere is the shape of a clean sweep. A project whose
        repositories cannot be addressed must not borrow that shape — the whole
        point of the screen is telling a true picture from an empty one."""
        _resolved.append(ReposToSync(problem="the project has no repositories"))

        result = await _run()

        assert result.errors == ["the project has no repositories"]
        assert result.repos_synced == 0
        assert _sweep_calls == [], "must not sweep an empty repository set"

    async def test_the_workflow_id_is_per_project(self) -> None:
        """Deterministic, so a second click attaches to the running sweep instead
        of starting a rival one that races its writes."""
        assert branch_sync_workflow_id(PID) == f"branch-sync-{PID}"


@pytest.mark.asyncio
class TestTheRefreshComesFirst:
    """The button's whole promise (B1.5.b, fixed after the first live e2e).

    It answers "is Council's picture of my repositories still true RIGHT NOW?",
    and the clone is otherwise only refreshed by an analysis. Without this the
    sweep read a stale clone and reported confidently: 6 branches while the forge
    had 8, with nothing saying the picture was old.
    """

    async def test_refs_are_refreshed_before_the_sweep(self) -> None:
        _resolved.append(
            ReposToSync(
                repos=[RepoToSync(name="api", repo_id=REPO_A)],
                owner_user_id="owner-1",
            ),
        )
        await _run(user_id="u1")

        assert _refresh_calls, "the sweep read the clone without refreshing it"
        assert _sweep_calls, "nothing was swept"

    async def test_it_refreshes_the_project_being_swept(self) -> None:
        _resolved.append(
            ReposToSync(
                repos=[RepoToSync(name="api", repo_id=REPO_A)],
                owner_user_id="owner-1",
            ),
        )
        await _run(user_id="u1")

        assert _refresh_calls[0][0] == PID

    async def test_it_uses_the_owner_identity_the_resolve_returned(self) -> None:
        """Credentials for a private repository hang off the project owner, not
        off whoever pressed the button (ADR-024 §3)."""
        _resolved.append(
            ReposToSync(
                repos=[RepoToSync(name="api", repo_id=REPO_A)],
                owner_user_id="owner-1",
            ),
        )
        await _run(user_id="clicker")

        assert _refresh_calls[0][1] == "owner-1"


@pytest.mark.asyncio
class TestWhatTheOverlayRecomputeSends:
    """The dispatch AF-205 was observed on, and the first orchestrator-side test of it.

    ``run_branch_overlay_analysis`` runs on ANOTHER worker's queue, scheduled by name, so
    nothing in this package could see its arguments. It grew from nine to eleven positional
    arguments in one commit and broke a worker that had not been rebuilt yet — with no test
    anywhere between the two halves. Now the eleven fields are one object, and this is what
    watches them.
    """

    @staticmethod
    def _sweep_with_one_stale_branch() -> None:
        _resolved.append(
            ReposToSync(
                repos=[RepoToSync(name="api", repo_id=REPO_A)],
                owner_user_id="owner-1",
            ),
        )

    async def test_the_recompute_carries_both_ends_of_the_comparison(self) -> None:
        """An overlay is a difference FROM a base, so the base must travel with it.

        ``base_sha``/``base_branch`` were the two fields whose arrival broke the wire. They
        come from the PLAN rather than being re-read, because the plan is the only moment
        both ends of the comparison are known to be the ones this pass used.
        """
        self._sweep_with_one_stale_branch()
        _sweep_result.append(
            BranchSyncResult(
                stale_overlays=[
                    StaleOverlaySpec(repo_id=REPO_A, branch="feat/x", reason="tip_moved"),
                ],
            ),
        )

        await _run()

        assert len(_overlay_jobs) == 1
        job = _overlay_jobs[0]
        assert (job.branch, job.tip_sha) == ("feat/x", "tip-9")
        assert (job.base_branch, job.base_sha) == ("main", "base-4")
        assert (job.repo_id, job.project_id) == (REPO_A, PID)
        assert job.rescan == ["api/a.py"]
        # ``keep`` is the overlay's whole content and ``rescan`` only the changed part;
        # sending one for the other re-derives the branch on every push, or prunes it away.
        assert job.keep == ["api/a.py", "api/b.py"]
        assert job.tree_path == "/clones/exports/feat/x"

    async def test_an_export_refused_for_disk_space_is_named_on_the_pass_and_not_retried(
        self,
    ) -> None:
        """The refusal is the REAL activity's (`overlay_no_room`), not a lookalike: the words a
        person reads on the sweep's row are the ones the activity raises. Non-retryable, so the
        same tree is not written twice onto a disk that is already short."""
        self._sweep_with_one_stale_branch()
        _sweep_result.append(
            BranchSyncResult(
                stale_overlays=[
                    StaleOverlaySpec(repo_id=REPO_A, branch="feat/x", reason="tip_moved"),
                ],
            ),
        )
        refusal = overlay_no_room("feat/x", available=3 * 2**30, tree=2**30, reserve=10 * 2**30)
        _export_raises.append(refusal)

        result = await _run()

        assert _export_calls == ["feat/x"], "a refusal for disk space was retried"
        assert _overlay_jobs == [], "the recompute ran without an exported tree"
        assert f"overlay feat/x: {refusal.message}" in result.errors, result.errors
        assert any("not enough free disk" in e for e in _journalled[-1].errors), _journalled

    async def test_a_settled_project_orders_no_recompute(self) -> None:
        """The control: no stale overlay, no dispatch — otherwise the assertion above
        would pass on a chain that runs unconditionally."""
        self._sweep_with_one_stale_branch()

        await _run()

        assert _overlay_jobs == []


@pytest.mark.asyncio
class TestThePassJournalsItself:
    """Audit AF-204: the numbers survive the pass that produced them.

    The scheduled fire used to AWAIT this workflow so it could add up ``overlays_deferred``
    and ``overlays_dormant`` — and waiting is what let one project with 777 branches occupy
    the whole hourly interval, with the schedule's SKIP policy then dropping the next fire.
    The fire now starts each pass and walks away, so a number it does not collect has to be
    written by whoever measured it. That is here.
    """

    async def test_the_row_carries_what_the_budget_held_back(self) -> None:
        """Five overlays rebuilt out of ninety must not read as "five branches lag"."""
        _resolved.append(
            ReposToSync(
                repos=[RepoToSync(name="api", repo_id=REPO_A)],
                owner_user_id="owner-1",
            ),
        )
        _sweep_result.append(
            BranchSyncResult(
                repos_synced=1, branches_upserted=7, edges_written=2, marked_deleted=1,
                overlays_deferred=12, overlays_dormant=300, overlays_inactive=5,
                refused=["web: graph refused an empty report"],
                stale_overlays=[
                    StaleOverlaySpec(repo_id=REPO_A, branch="feat/x", reason="tip_moved"),
                ],
            ),
        )

        await _run(user_id="clicker-9")

        assert len(_journalled) == 1
        row = _journalled[0]
        assert (row.overlays_deferred, row.overlays_dormant) == (12, 300)
        # Merged or never-pushed lines the queue left out on purpose (northwind, 2026-09-17).
        assert row.overlays_inactive == 5
        # Ordered and finished, separately (AF-256): the pass acted on one stale overlay
        # and that rebuild completed. A single number could not tell those apart.
        assert (row.overlays_ordered, row.overlays_rebuilt) == (1, 1)
        assert (row.repos_synced, row.branches_upserted) == (1, 7)
        # Named, not counted: a refusal means the graph protected itself from an empty report.
        assert row.refused == ["web: graph refused an empty report"]
        assert row.started_at and row.finished_at

    async def test_an_order_the_planner_declined_reaches_the_row_with_its_reason(
        self,
    ) -> None:
        """ADR-107. An overlay that CANNOT be rebuilt is not a rebuild that failed.

        The base branch is the permanent case: it is stale by the graph's rule, it can never
        leave the stale set by being rebuilt, and before this the pass reported `0 of 1`
        every hour for ever — the shape of something broken. Now the reason is in the row a
        person reads, and the count says how many rebuilds were POSSIBLE.
        """
        _resolved.append(
            ReposToSync(
                repos=[RepoToSync(name="api", repo_id=REPO_A)], owner_user_id="owner-1",
            ),
        )
        _sweep_result.append(
            BranchSyncResult(
                repos_synced=1,
                stale_overlays=[
                    StaleOverlaySpec(repo_id=REPO_A, branch="main", reason="tip_moved"),
                ],
            ),
        )
        _plan_skips.append(
            OverlaySkip(repo_id=REPO_A, branch="main", reason="it IS the base branch"),
        )

        await _run()

        row = _journalled[0]
        assert any("main" in e and "base branch" in e for e in row.errors), row.errors
        # Ordered still counts what the graph called stale — that is what the graph said.
        # What must NOT happen is the rebuild count reading as a failure.
        assert row.overlays_ordered == 1

    async def test_the_control_a_plannable_order_is_not_reported_as_declined(self) -> None:
        """Without it, a workflow that filed EVERY order as declined would pass above."""
        _resolved.append(
            ReposToSync(
                repos=[RepoToSync(name="api", repo_id=REPO_A)], owner_user_id="owner-1",
            ),
        )
        _sweep_result.append(
            BranchSyncResult(
                repos_synced=1,
                stale_overlays=[
                    StaleOverlaySpec(repo_id=REPO_A, branch="feat/x", reason="tip_moved"),
                ],
            ),
        )

        await _run()

        row = _journalled[0]
        assert row.errors == []
        assert (row.overlays_ordered, row.overlays_rebuilt) == (1, 1)

    async def test_a_pass_that_could_not_resolve_still_leaves_a_row(self) -> None:
        """The control, and the case that matters most.

        A project whose repositories cannot be addressed produces zeros everywhere — the
        exact shape of a clean sweep. If that pass wrote no row at all, the screen would show
        the LAST successful sweep and call the project fresh.
        """
        _resolved.append(ReposToSync(problem="the project has no repositories"))

        await _run()

        assert len(_journalled) == 1
        assert _journalled[0].errors == ["the project has no repositories"]
        assert _journalled[0].repos_synced == 0

    async def test_the_trigger_defaults_to_the_human_who_pressed_the_button(self) -> None:
        """The button is the caller that predates the field, so an unset trigger is a click.

        A screen that could not tell a click from the schedule would report a human's refresh
        as system freshness.
        """
        _resolved.append(
            ReposToSync(
                repos=[RepoToSync(name="api", repo_id=REPO_A)],
                owner_user_id="owner-1",
            ),
        )

        await _run()

        assert _journalled[0].trigger == "manual"


@pytest.mark.asyncio
class TestAForgeThatCouldNotBeReadReachesTheRow:
    """Defect E (2026-09-23): the refresh knew which forge it could not read, and the pass
    journalled `errors: []` — a row that read exactly like a fresh pass. The sweep that follows
    reads the clone as Council last saw it, so the row, the button's result and the review page
    (`RunReviewControl`: "Could not read: …") must all say which repository that was."""

    async def test_the_repository_is_named_in_the_row_and_in_the_result(self) -> None:
        _resolved.append(
            ReposToSync(repos=[RepoToSync(name="api", repo_id=REPO_A)], owner_user_id="o"),
        )
        unread = "Reading the branches of api from its forge failed: git ls-remote failed: boom"
        _refresh_unread.append(unread)

        result = await _run(user_id="u1")

        assert unread in result.errors
        [row] = _journalled
        assert unread in row.errors
        assert _sweep_calls, "one unreadable forge must not stop the pass sweeping what it has"

    async def test_the_control_a_readable_forge_adds_nothing(self) -> None:
        _resolved.append(
            ReposToSync(repos=[RepoToSync(name="api", repo_id=REPO_A)], owner_user_id="o"),
        )

        result = await _run(user_id="u1")

        assert result.errors == []
        [row] = _journalled
        assert row.errors == []


@pytest.mark.asyncio
class TestTheJournalCarriesWhatTheSweepMeasured:
    """Every field the journal row shares with the sweep's result is the sweep's own number.

    Derived from the two dataclasses rather than listed: ADR-167 and ADR-168 added four fields to
    both, and a list kept in this file is how the workflow would drop the fifth.
    """

    #: Measured by the workflow itself after the recompute loop, not copied from the sweep.
    _OWN = frozenset({"overlays_rebuilt"})

    async def test_every_shared_field_is_copied(self) -> None:
        from dataclasses import fields

        _resolved.append(
            ReposToSync(repos=[RepoToSync(name="api", repo_id=REPO_A)], owner_user_id="o"),
        )
        shared = (
            {f.name for f in fields(BranchSyncRunReport)} & {f.name for f in fields(BranchSyncResult)}
        ) - self._OWN
        # A floor on the derived population, so a broken derivation cannot pass empty.
        assert {"anchors_readmitted", "deletions_deferred", "content_merges_unchecked"} <= shared
        values: dict[str, Any] = {}
        for position, name in enumerate(sorted(shared), start=1):
            default = getattr(BranchSyncResult(), name)
            if isinstance(default, bool):
                values[name] = not default
            elif isinstance(default, list):
                values[name] = [f"{name}-line"]
            else:  # an int, or an unmeasured None
                values[name] = 100 + position
        _sweep_result.append(BranchSyncResult(**values))

        await _run(user_id="u1")

        [row] = _journalled
        for name in sorted(shared):
            assert getattr(row, name) == values[name], f"{name} did not reach the journal"

    async def test_an_unmeasured_counter_stays_unmeasured(self) -> None:
        _resolved.append(
            ReposToSync(repos=[RepoToSync(name="api", repo_id=REPO_A)], owner_user_id="o"),
        )
        _sweep_result.append(BranchSyncResult(repos_synced=1))

        await _run(user_id="u1")

        [row] = _journalled
        for name in (
            "anchors_readmitted", "anchors_undecided", "deletions_deferred",
            "content_merges_unchecked",
        ):
            assert getattr(row, name) is None, f"{name}: 'not measured' became a number"
