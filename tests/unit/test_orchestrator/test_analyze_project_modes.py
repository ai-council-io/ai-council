"""Tests for ``AnalyzeProjectWorkflow`` ADR-027 two-speed mode dispatch (T11.2).

Step 2 of the workflow picks one of three analysis activities by
``AnalyzeProjectInput.mode``:

* ``"full"`` (default) → ``run_full_analysis`` (takes an explicit ``layers`` arg).
* ``"hot"``            → ``run_hot_analysis``  (HOT_LAYERS, no ``layers`` arg).
* ``"batch"``          → ``run_batch_analysis`` (BATCH_LAYERS, no ``layers`` arg).

Unknown modes are a call-site programming error → non-retryable failure.

Legacy single-repo projects here use ``provider="local"`` so the clone step is
skipped — the clone-branch behaviour is covered by
``test_analyze_project_clone_step.py``.

The file also drives the REPOS-mode path (ADR-046) as an ordinary case, through
the same runner and the same fake set. It did not, until audit AF-203: every
input was single-repo, so steps 2.6b, 2.6c-under-repos and 2.7's per-repo half
were not failing — they were not running, and a step that never runs logs nothing
for ``_a_swallowed_step_is_a_failed_test`` to catch. ``_repos_input`` is therefore
a realistic project: several repositories, one of them on a forge, one of them not
yet addressable by the graph.

Activities run outside the Temporal sandbox so capture state is test-visible.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import timedelta
from typing import Any

import pytest
from ai_council_shared.analysis_contract import (
    ExternalSourceSelectionInput,
    LayeredAnalysisInput,
    VectorizeProjectInput,
)
from orchestrator_service.activities.forge_credentials import ForgeCredentialResult
from orchestrator_service.activities.prepare_project_root import (
    PreparedRepo,
    PrepareProjectRootResult,
    RepoToPrepare,
)
from orchestrator_service.activities.sync_branches import (
    BranchSyncResult,
    RepoToSync,
)
from orchestrator_service.analysis_request import AnalyzeProjectInput
from orchestrator_service.workflow_ids import branch_sync_workflow_id
from orchestrator_service.workflows.analyze_project import (
    _EXTERNAL_PHASE_START,
    AnalyzeProjectWorkflow,
)
from orchestrator_service.workflows.sync_branches import SyncBranchesInput
from temporalio import activity, workflow
from temporalio.client import WorkflowExecutionStatus, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-analyze-modes"
ANALYSIS_QUEUE = "ai-council-analysis"

#: Wall-clock ceiling for one workflow under test. Generous for a run whose
#: every activity is a fake, tight enough that an infinite workflow-task retry
#: reports as a failed test rather than a stalled suite.
_RUN_CEILING_SECONDS = 30


# ---------------------------------------------------------------------------
# Capture-style fakes. The three analysis activities have DIFFERENT
# signatures (full takes ``layers``; hot/batch do not) — each records the
# mode it represents plus the args it actually received.
# ---------------------------------------------------------------------------


_calls: dict[str, list[Any]] = {}


def _record(name: str, *args: Any) -> None:
    _calls.setdefault(name, []).append(args)
    # One sequence across every fake, for the tests that ask what happened BEFORE what.
    _calls.setdefault("_order", []).append((name, args))


def _position(name: str, *prefix: Any) -> int:
    """Where the first call of ``name`` whose arguments start with ``prefix`` sits in ``_order``."""
    return next(
        index for index, (called, args) in enumerate(_calls["_order"])
        if called == name and args[: len(prefix)] == prefix
    )


@activity.defn(name="parse_project")
async def fake_parse(
    project_id: str, repository_url: str, languages: list[str],
) -> dict[str, Any]:
    return {
        "success": True,
        "project_id": project_id,
        "project_path": repository_url,
        "file_count": 1,
        "errors": [],
    }


_ANALYSIS_RESULT = {
    "layers_completed": ["L1"],
    "errors": [],
    "stats": {"nodes": 0, "edges": 0, "vectors": 0},
}


@activity.defn(name="run_full_analysis")
async def fake_run_full_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    _record(
        "full", job.project_path, job.project_id, job.languages, job.layers,
        job.job_id, job.changed_files, job.vectorize,
    )
    return _ANALYSIS_RESULT


@activity.defn(name="run_hot_analysis")
async def fake_run_hot_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    _record(
        "hot", job.project_path, job.project_id, job.languages, job.job_id,
        job.changed_files, job.vectorize,
    )
    return _ANALYSIS_RESULT


@activity.defn(name="run_batch_analysis")
async def fake_run_batch_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    _record(
        "batch", job.project_path, job.project_id, job.languages, job.job_id,
        job.changed_files, job.vectorize,
    )
    return _ANALYSIS_RESULT


# When True the fake vectorize activity raises — models a vector-service /
# embedding failure so tests can assert the completed_with_errors path.
_vectorize_fail = False


# The REAL payload type on both sides: a fake taking a bare id would have gone on
# passing while the workflow sent an object, and proved the shape it invented (AF-254).
@activity.defn(name="vectorize_project")
async def fake_vectorize_project(job: VectorizeProjectInput) -> dict[str, Any]:
    _record("vectorize", job.project_id)
    if _vectorize_fail:
        raise RuntimeError("qdrant unavailable")
    return {"vectors": 0, "duration_seconds": 0.0}


# Both rebind fakes return the shape graph-service really answers with, NOT
# ``None``. ``None`` decodes clean against ANY dict annotation (verified in
# ``test_an_activity_result_must_decode_in_the_workflow.py``), so a ``-> None``
# fake silently vouches for whatever hint the real activity carries — which is
# how the same latent defect sat in both of these unnoticed.
#: "full" — the pass covered everything; "short" — it stopped at its budget having advanced;
#: "stalled" — it stopped at its budget having advanced NOTHING; "fail" — the activity raised
#: (a killed rebind reaches the workflow as a timeout).
_rebind_outcome = "full"

#: The keys graph-service really answers with — held against the producers by
#: ``TestRebindCoverageReachesTheJobRecord.test_the_fakes_answer_in_the_producers_shape``.
_CONVENTIONS_REBOUND = {"conventions_processed": 5, "conventions_available": 5, "total_bindings": 7}
_KNOWLEDGE_REBOUND = {"entries_processed": 10, "entries_available": 10, "total_links": 11}


@activity.defn(name="rebind_conventions")
async def fake_rebind_conventions(project_id: str) -> dict[str, Any]:
    _record("rebind_conv", project_id)
    if _rebind_outcome == "fail":
        raise RuntimeError("graph-service unreachable")
    if _rebind_outcome == "short":
        return {**_CONVENTIONS_REBOUND, "conventions_processed": 2}
    if _rebind_outcome == "stalled":
        return {**_CONVENTIONS_REBOUND, "conventions_processed": 0}
    return dict(_CONVENTIONS_REBOUND)


@activity.defn(name="rebind_knowledge")
async def fake_rebind_knowledge(project_id: str) -> dict[str, Any]:
    _record("rebind_know", project_id)
    if _rebind_outcome == "fail":
        raise RuntimeError("graph-service unreachable")
    if _rebind_outcome == "short":
        return {**_KNOWLEDGE_REBOUND, "entries_processed": 3}
    if _rebind_outcome == "stalled":
        return {**_KNOWLEDGE_REBOUND, "entries_processed": 0}
    return dict(_KNOWLEDGE_REBOUND)


@activity.defn(name="publish_event")
async def fake_publish(project_id: str, status: str, errors: list[str]) -> None:
    _record("publish", project_id, status, errors)


@activity.defn(name="update_job_progress")
async def fake_update_progress(
    job_id: str,
    status: str,
    current_layer: str,
    progress: float,
    error_message: str = "",
    repo_heads_json: str = "",
    notices: list[str] | None = None,
    commits_json: str = "",
) -> None:
    _record("progress", job_id, status, current_layer, progress, error_message, notices or [])


# What the fake ``create_analysis_job`` returns. Tests set it to "" to model
# the errors-as-data degradation ("could not create a job in state-service").
_created_job_id = "job-auto-1"


@activity.defn(name="create_analysis_job")
async def fake_create_job(project_id: str) -> str:
    _record("create_job", project_id)
    return _created_job_id


#: What graph-service really answers ``reconcile_edges`` with — counts PLUS
#: ``scope``/``kinds``/``at``/``full_scope``/``branch``. The fake carries the
#: whole shape on purpose: a fake trimmed to the counts would agree with any
#: annotation the author happened to write, which is precisely how a
#: ``dict[str, int]`` hint on ``version_project_edges`` reached production and
#: stranded seven analyses at 61% (2026-08-18). Kept in sync by
#: ``test_an_activity_result_must_decode_in_the_workflow.py``, which builds the
#: same payload from the real producer.
def _edge_versioning_payload(project_id: str, full_scope: bool, branch: str) -> dict[str, Any]:
    return {
        "unchanged": 0,
        "changed": 0,
        "appeared": 0,
        "disappeared": 0,
        "out_of_scope": 0,
        "applied_at_count": 0,
        "scope": project_id,
        "kinds": ["DEPENDS_ON"],
        "at": "2026-01-01T00:00:00Z",
        "full_scope": full_scope,
        "observed": 0,
        "scope_fqns": 0,
        "branch": branch,
    }


@activity.defn(name="version_project_edges")
async def fake_version_project_edges(
    project_id: str, full_scope: bool, branch: str = "", repo_id: str = "",
) -> dict[str, Any]:
    _record("version_edges", project_id, full_scope, branch, repo_id)
    return _edge_versioning_payload(project_id, full_scope, branch)


# When True the fake branch sweep raises — models the "clone briefly unreadable" case the
# step declares non-critical, so the swallow and the no-retry can be asserted by effect.
_sync_branches_fail = False


@activity.defn(name="sync_project_branches")
async def fake_sync_project_branches(
    project_id: str,
    repos: list[RepoToSync],
    known_parents: dict[str, str] | None = None,
    owner_user_id: str = "",
) -> BranchSyncResult:
    """Returns the REAL result type, and takes the REAL argument types.

    The result half is not cosmetic. It used to answer with a dict of counters, which nothing
    noticed because no test in this file ran step 2.6b — every input here was single-repo, and
    the step is gated on resolved repositories. The first test that DID reach it found the
    workflow unable to decode the result (`refused` is a list of repository names, not a
    count), which fails the workflow TASK: no exception the step could swallow, no failure,
    just a run that never ends.

    The argument half is what makes the step checkable at all (AF-203). With `*args: object`
    Temporal decodes each argument against `object`, so the recorded repository list arrives
    as raw dicts and an assertion about WHICH repositories were sent can only be written
    against the wire format. Named parameters with their real types hand the test the same
    objects the production activity receives.
    """
    _record("sync_branches", project_id, repos, known_parents, owner_user_id)
    if _sync_branches_fail:
        raise RuntimeError("clone briefly unreadable")
    return BranchSyncResult(repos_synced=len(repos))


@activity.defn(name="get_enabled_external_sources")
async def fake_get_enabled_external_sources(
    job: ExternalSourceSelectionInput,
) -> list[dict[str, str]]:
    """No external source configured — the optionality invariant's empty case."""
    _record("external_sources", job.project_id, job.project_path, job.repo_dirs)
    return []


@activity.defn(name="set_project_last_batch_sha")
async def fake_set_last_batch_sha(project_id: str, sha: str) -> bool:
    _record("stamp", project_id, sha)
    return True


@activity.defn(name="set_repository_batch_sha")
async def fake_set_repository_batch_sha(repository_id: str, sha: str) -> bool:
    """Repos-mode stamps the watermark per repository, which single-repo inputs never reach."""
    _record("stamp_repo", repository_id, sha)
    return True


@activity.defn(name="record_described_commits")
async def fake_record_described_commits(project_id: str, commits: dict[str, str]) -> dict[str, Any]:
    """Repos-mode tells the graph which commit each repository was read at (KR-66) — reached
    whenever the preparation step returned start commits."""
    _record("described", project_id, commits)
    return {"recorded_repo_ids": sorted(commits), "without_base_line": []}


@activity.defn(name="get_forge_push_credential")
async def fake_get_forge_push_credential(
    user_id: str, provider: str, provider_repo_id: str, canonical_url: str = "",
) -> ForgeCredentialResult:
    """A repos-mode project with a forge repository mints a clone credential per repo.

    Registered here because a realistic multi-repo project is not three local checkouts: the
    shape ADR-046 exists for is a project whose repositories live on a forge, and leaving
    this unregistered made the whole repos path unreachable from the ordinary runner.
    """
    _record("forge_credential", user_id, provider, provider_repo_id)
    return ForgeCredentialResult(username="oauth2", token="tkn")


@activity.defn(name="prepare_project_root")
async def fake_prepare_project_root(
    project_id: str, repos: list[RepoToPrepare], project_name: str = "",
) -> PrepareProjectRootResult:
    """Repos-mode needs a root; the preparation itself is proven elsewhere.

    The annotations are the REAL types, not `Any`: Temporal decodes an activity's arguments
    against them, and `list[Any]` hands the fake raw dicts.
    """
    _record("prepare_root", project_id)
    return PrepareProjectRootResult(
        project_root=f"/clones/{project_id}",
        repos=[
            PreparedRepo(
                name=r.name, path=f"/clones/{project_id}/{r.name}",
                head_sha=f"sha-{r.name}", resolved_branch=r.branch or "main",
            )
            for r in repos
        ],
    )


#: Records every project whose branch sweep the analysis asked for.
_refresh_requests: list[str] = []


@workflow.defn(name="SyncBranchesWorkflow", sandboxed=False)
class FastFakeBranchSync:
    """The child step 2.6d starts, answering at once.

    Registered in the ordinary runner so a repos-mode input is an ORDINARY case here rather
    than one with its own worker (AF-203). Without a stand-in, step 2.6d fails to start the
    child, swallows it as non-critical, and `_a_swallowed_step_is_a_failed_test` turns that
    into a red test — correctly, but for a reason that hides every other repos-mode step.

    ``sandboxed=False`` because it lives in a pytest module: the workflow sandbox re-imports
    the defining module per task, and re-importing a test module hangs on the plugin machinery.
    """

    @workflow.run
    async def run(self, inp: SyncBranchesInput) -> BranchSyncResult:
        _refresh_requests.append(inp.project_id)
        return BranchSyncResult()


_ALL_ACTIVITIES = [
    fake_parse,
    fake_run_full_analysis,
    fake_run_hot_analysis,
    fake_run_batch_analysis,
    fake_vectorize_project,
    fake_rebind_conventions,
    fake_rebind_knowledge,
    fake_publish,
    fake_update_progress,
    fake_set_last_batch_sha,
    fake_create_job,
    fake_version_project_edges,
    fake_sync_project_branches,
    # Repos-mode is an ordinary case in this file, so the activities only it reaches belong
    # in the ordinary set. They used to sit below, wired into one test's private worker —
    # which is why steps 2.6b and 2.7's per-repo half had no assertion anywhere (AF-203).
    fake_prepare_project_root,
    fake_set_repository_batch_sha,
    fake_record_described_commits,
    fake_get_forge_push_credential,
]


@pytest.fixture(autouse=True)
def _reset() -> None:
    global _created_job_id, _vectorize_fail, _sync_branches_fail, _rebind_outcome
    _calls.clear()
    _created_job_id = "job-auto-1"
    _vectorize_fail = False
    _sync_branches_fail = False
    _rebind_outcome = "full"


async def _run(
    env: WorkflowEnvironment,
    inp: AnalyzeProjectInput,
    activities: list[Any] | None = None,
) -> Any:
    """Run one workflow. ``activities`` overrides the fake set (guard tripwire)."""

    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    main_worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[AnalyzeProjectWorkflow, FastFakeBranchSync],
        activities=_ALL_ACTIVITIES if activities is None else activities,
    )
    # The analysis activities are dispatched to a separate task queue.
    analysis_worker = Worker(
        env.client,
        task_queue=ANALYSIS_QUEUE,
        activities=[
            fake_run_full_analysis,
            fake_run_hot_analysis,
            fake_run_batch_analysis,
            fake_vectorize_project,
            fake_get_enabled_external_sources,
        ],
    )
    tasks = [
        asyncio.create_task(_serve(main_worker)),
        asyncio.create_task(_serve(analysis_worker)),
    ]
    try:
        return await env.client.execute_workflow(
            AnalyzeProjectWorkflow.run,
            inp,
            id=f"test-analyze-modes-{inp.project_id}",
            task_queue=QUEUE,
            # Production bounds this run too (the queue passes
            # ``_CHILD_ANALYSIS_TIMEOUT``), and here the bound has a second job:
            # a workflow task that cannot be decoded is retried by Temporal
            # FOREVER, so without a ceiling a broken activity annotation turns
            # this file into a hang instead of a failure — the shape that cost
            # 12 minutes of head-scratching in the backup-activity incident.
            execution_timeout=timedelta(seconds=_RUN_CEILING_SECONDS),
        )
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _local_input(
    project_id: str,
    mode: str | None = None,
    commit_sha: str | None = None,
    layers: list[str] | None = None,
    job_id: str | None = None,
) -> AnalyzeProjectInput:
    kwargs: dict[str, Any] = {
        "project_id": project_id,
        "repository_url": "/projects/legacy",
        "languages": ["python"],
        "provider": "local",
    }
    if mode is not None:
        kwargs["mode"] = mode
    if commit_sha is not None:
        kwargs["commit_sha"] = commit_sha
    if layers is not None:
        kwargs["layers"] = layers
    if job_id is not None:
        kwargs["job_id"] = job_id
    return AnalyzeProjectInput(**kwargs)


@pytest.mark.asyncio
class TestModeDispatch:
    async def test_default_mode_runs_full_analysis(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("proj-default"))
        assert out.status == "completed"
        assert "full" in _calls
        assert "hot" not in _calls
        assert "batch" not in _calls
        # full receives the explicit layers arg (None here = all) plus the
        # trailing ``vectorize`` flag — deferred (False) for the heavy modes.
        path, pid, langs, layers, job_id, changed, vectorize = _calls["full"][0]
        assert pid == "proj-default"
        assert layers is None
        assert vectorize is False
        # Embedding is deferred to a background activity off the critical path,
        # which then publishes ``vectors_ready``.
        assert _calls.get("vectorize") == [("proj-default",)]
        assert ("proj-default", "vectors_ready", []) in _calls["publish"]

    async def test_hot_mode_runs_hot_analysis(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("proj-hot", mode="hot"))
        assert out.status == "completed"
        assert "hot" in _calls
        assert "full" not in _calls
        assert "batch" not in _calls
        # hot signature omits the layers arg (5 base + trailing vectorize = 6).
        assert len(_calls["hot"][0]) == 6
        # hot embeds inline (vectorize=True) and runs NO background vectorize.
        assert _calls["hot"][0][-1] is True
        assert "vectorize" not in _calls

    async def test_batch_mode_runs_batch_analysis(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("proj-batch", mode="batch"))
        assert out.status == "completed"
        assert "batch" in _calls
        assert "full" not in _calls
        assert "hot" not in _calls
        assert len(_calls["batch"][0]) == 6
        # batch defers embedding (vectorize=False) → background vectorize runs.
        assert _calls["batch"][0][-1] is False
        assert _calls.get("vectorize") == [("proj-batch",)]

    async def test_rebind_runs_for_hot_mode(self) -> None:
        # Convention/knowledge rebinding must run regardless of mode (hot
        # recomputes L6_conventions, so bindings need refreshing).
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _local_input("proj-hot-rebind", mode="hot"))
        assert "rebind_conv" in _calls
        assert "rebind_know" in _calls

    async def test_unknown_mode_fails_without_running_analysis(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            with pytest.raises(WorkflowFailureError):
                await _run(env, _local_input("proj-bad", mode="sideways"))
        # Mode validation happens before any analysis activity is dispatched.
        assert "full" not in _calls
        assert "hot" not in _calls
        assert "batch" not in _calls


@pytest.mark.asyncio
class TestTheSwallowedStepGuard:
    """The guard's own tripwire — a gate nobody tests is a gate nobody has.

    Its first version read ``caplog.records`` in the teardown phase, where that
    list holds teardown's records and is therefore always empty: it passed on
    every test in this file, including the runs where step 2.6c was failing.
    This test pins the thing that was wrong — that a real swallow reaches the
    records the guard reads.
    """

    @pytest.mark.expects_swallowed_step
    async def test_a_real_swallow_lands_in_the_records_the_guard_reads(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        without_edge_versioning = [
            fake for fake in _ALL_ACTIVITIES if fake is not fake_version_project_edges
        ]
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env, _local_input("p-guard"), activities=without_edge_versioning,
            )
        # The analysis still "succeeds" — that is the whole trap.
        assert out.status == "completed"
        assert "version_edges" not in _calls
        assert [
            record.getMessage()
            for record in caplog.records
            if "(non-critical)" in record.getMessage()
        ], "the guard cannot see a swallow it is supposed to fail on"


@pytest.mark.asyncio
class TestTheNonCriticalTail:
    """Steps 2.5-2.8 run and are OBSERVED, not merely tolerated.

    Every one of them is wrapped in ``except Exception`` and called
    non-critical, which for two years meant "and therefore unverified": step
    2.6c had no fake registered at all, so it failed as "activity not
    registered", the swallow ate it and this file stayed green while the step
    carried the defect that stranded seven analyses (2026-08-18). The autouse
    guard makes a swallow fail the test; these assertions make the step's
    ARGUMENTS visible, because "it ran" and "it ran with the right scope" are
    different claims — and ``full_scope`` is the one whose wrong value silently
    retires live edges.
    """

    async def test_a_full_run_versions_edges_with_full_scope(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("p-edges"))
        assert out.status == "completed"
        project_id, full_scope, branch, repo_id = _calls["version_edges"][0]
        assert project_id == "p-edges"
        # No changed-file list was given, so the run looked at everything and
        # IS entitled to retire what it did not see.
        assert full_scope is True
        assert (branch, repo_id) == ("", "")

    async def test_an_incremental_run_never_claims_full_scope(self) -> None:
        inp = _local_input("p-edges-inc", layers=["L1_structure"])
        inp.changed_files = ["a.py"]
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, inp)
        _project_id, full_scope, _branch, _repo_id = _calls["version_edges"][0]
        assert full_scope is False, (
            "a partial run that claims full scope stamps valid_until on live "
            "edges — the worst outcome the mechanism can produce"
        )

    async def test_external_sources_are_consulted_on_a_full_run(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _local_input("p-ext"))
        assert _calls["external_sources"][0][0] == "p-ext"

    async def test_hot_mode_skips_external_sources(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _local_input("p-ext-hot", mode="hot"))
        assert "external_sources" not in _calls


@pytest.mark.asyncio
class TestJobAutoCreation:
    """A workflow started without a ``job_id`` (sweep-initiated: nightly full
    sweep, push-poll hot) creates its own job row via ``create_analysis_job``
    so the analysis is visible in the UI dashboard, exactly like a
    servicer-initiated run. A provided ``job_id`` (manual path) bypasses
    creation; a failed creation degrades to the old invisible-but-running
    behaviour instead of failing the analysis."""

    async def test_missing_job_id_creates_job_and_reports_progress(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("p-auto"))
        assert out.status == "completed"
        assert _calls.get("create_job") == [("p-auto",)]
        # Every progress update runs under the freshly created job id, and the
        # run finishes with a terminal "completed" update.
        progress = _calls["progress"]
        assert all(call[0] == "job-auto-1" for call in progress)
        assert progress[-1][1] == "completed"

    async def test_provided_job_id_skips_creation(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("p-manual", job_id="job-manual"))
        assert out.status == "completed"
        assert "create_job" not in _calls
        assert all(call[0] == "job-manual" for call in _calls["progress"])

    async def test_creation_failure_degrades_to_no_progress(self) -> None:
        global _created_job_id
        _created_job_id = ""  # errors-as-data: activity could not create a job
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("p-degraded"))
        # The analysis itself still completes; it is just invisible in the UI.
        assert out.status == "completed"
        assert _calls.get("create_job") == [("p-degraded",)]
        assert "progress" not in _calls


@pytest.mark.asyncio
class TestRebindCoverageReachesTheJobRecord:
    """What a rebind did is on the job record — as a failure only when it IS one.

    Both halves used to reach a workflow log line and nothing else — "(non-critical)" — so the
    person reading the job saw COMPLETED while big-crm's conventions and knowledge went
    without a full rebind in every analysis from 2026-09-20 (Prometheus ``activity_timeout``,
    11 of 11). The fix put every shortfall into the run's errors, and that over-corrected: a pass
    that advanced its frontier and stopped at its budget is the mechanism working as designed
    (ADR-137), yet it turned every analysis of a large project amber with "fix them and run the
    analysis again" — ai-council 2026-09-29, 184 of 1 949, nothing for anyone to fix.

    So there are two channels. A pass that advanced is a NOTICE on the job; a pass that advanced
    nothing — the frontier is stuck, which is what big-crm was — or that did not return is an
    ERROR, and only errors make the run ``completed_with_errors``.
    """

    async def test_a_pass_that_advanced_and_stopped_at_its_budget_is_a_notice(self) -> None:
        global _rebind_outcome
        _rebind_outcome = "short"
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("p-rebind-short"))

        assert out.status == "completed"
        final = _calls["progress"][-1]
        assert final[4] == "", "an advancing pass is not an error"
        notices = " | ".join(final[5])
        assert "3 of 10" in notices and "knowledge" in notices.lower(), notices
        assert "2 of 5" in notices and "convention" in notices.lower(), notices
        assert "fix" not in notices.lower(), "nothing here is for the reader to fix"
        assert out.notices == final[5]

    async def test_a_pass_that_advanced_nothing_is_an_error(self) -> None:
        global _rebind_outcome
        _rebind_outcome = "stalled"
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("p-rebind-stalled"))

        assert out.status == "completed_with_errors"
        final = _calls["progress"][-1]
        assert "0 of 10" in final[4] and "knowledge" in final[4].lower(), final[4]
        assert "0 of 5" in final[4] and "convention" in final[4].lower(), final[4]
        assert final[5] == [], "a stuck frontier is not also reported as progress"

    async def test_a_rebind_that_failed_names_its_cause(self) -> None:
        global _rebind_outcome
        _rebind_outcome = "fail"
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("p-rebind-fail"))

        assert out.status == "completed_with_errors"
        message = _calls["progress"][-1][4]
        assert message.count("graph-service unreachable") == 2, message

    async def test_the_control_a_full_pass_adds_nothing(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("p-rebind-full"))

        assert out.status == "completed"
        assert _calls["progress"][-1][4] == ""
        assert _calls["progress"][-1][5] == []
        assert out.notices == []

    async def test_the_fakes_answer_in_the_producers_shape(self) -> None:
        """Executed, not restated: the real producers over an empty graph give the key sets."""
        from graph_service.domain import conventions
        from graph_service.domain.knowledge import linking as knowledge_linking

        class _Empty:
            async def query(self, *_a: object, **_k: object) -> list[dict[str, Any]]:
                return []

        produced_conv = await conventions.rebind_all_conventions(_Empty(), "p")  # type: ignore[arg-type]
        produced_know = await knowledge_linking.rebind_all_knowledge(_Empty(), "p")  # type: ignore[arg-type]

        assert set(produced_conv) == set(_CONVENTIONS_REBOUND)
        assert set(produced_know) == set(_KNOWLEDGE_REBOUND)


@pytest.mark.asyncio
class TestVectorizationOnCriticalPath:
    """full/batch embed post-pipeline from the merged graph BEFORE the job is
    marked completed — ``completed`` means "graph AND vectors are in place".
    A vectorization failure is surfaced as ``completed_with_errors`` (and on
    the job's error_message) instead of a silent log warning; the graph stays
    intact and the next run's content-hash sync backfills the vectors."""

    async def test_vectorizing_phase_runs_before_completed(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("p-vec"))
        assert out.status == "completed"
        assert _calls.get("vectorize") == [("p-vec",)]
        statuses = [(call[1], call[2]) for call in _calls["progress"]]
        # The vectorizing phase is reported, and only then the terminal update.
        assert ("running", "vectorizing") in statuses
        assert statuses.index(("running", "vectorizing")) < statuses.index(
            ("completed", ""),
        )
        assert ("p-vec", "vectors_ready", []) in _calls["publish"]

    async def test_vectorization_failure_surfaces_in_status_and_job(self) -> None:
        global _vectorize_fail
        _vectorize_fail = True
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("p-vec-fail"))
        assert out.status == "completed_with_errors"
        assert any("ectoriz" in e for e in out.errors)
        # vectors_ready must NOT be announced for a failed embedding pass.
        assert ("p-vec-fail", "vectors_ready", []) not in _calls["publish"]
        # The terminal job update carries the error so the UI can show it.
        last = _calls["progress"][-1]
        assert last[1] == "completed"
        assert "ectoriz" in last[4]

    async def test_hot_mode_has_no_post_pipeline_pass(self) -> None:
        # hot embeds inline inside the analysis activity — no separate
        # vectorize_project step and no vectorizing phase.
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _local_input("p-vec-hot", mode="hot"))
        assert out.status == "completed"
        assert "vectorize" not in _calls
        assert all(call[2] != "vectorizing" for call in _calls["progress"])


@pytest.mark.asyncio
class TestTheRunSaysWhatItDoesAfterTheLayers:
    """Between the last layer and the scanner the run relinks conventions and knowledge and
    versions the architecture's edges (steps 2.5-2.7): a minute and a half on this project's own
    run, measured 2026-09-30 from its Temporal history (rebind_conventions 9.9 s,
    rebind_knowledge 59.8 s, version_project_edges 18.3 s). Nothing reported it, so the analysis
    page said the last layer was still running the whole time. It is reported as ``linking``,
    BEFORE the first of those steps starts — a report after it would describe the past."""

    async def test_linking_is_reported_before_the_relinking_starts(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _local_input("p-link", job_id="job-link"))
        linking = _position("progress", "job-link", "running", "linking")
        assert _position("full") < linking < _position("rebind_conv")
        running = [call[2] for call in _calls["progress"] if call[1] == "running"]
        assert running.index("analyzing") < running.index("linking") < running.index("vectorizing")

    async def test_linking_says_every_layer_is_done_and_the_scanner_has_not_begun(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _local_input("p-link-at", job_id="job-link-at"))
        (progress,) = [call[3] for call in _calls["progress"] if call[2] == "linking"]
        assert progress == _EXTERNAL_PHASE_START

    async def test_a_hot_run_reports_it_too(self) -> None:
        # hot has no post-pipeline embedding, but it relinks like every other mode.
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _local_input("p-link-hot", mode="hot", job_id="job-link-hot"))
        assert ("running", "linking") in [(call[1], call[2]) for call in _calls["progress"]]


@pytest.mark.asyncio
class TestBatchWatermarkStamp:
    """T11.3.b — a COMPLETE batch/full run stamps the watermark (last_batch_sha +
    the last_batch_at freshness timestamp); git-less local projects stamp with an
    empty SHA. hot and partial-layer runs never stamp."""

    async def test_batch_with_commit_sha_stamps_watermark(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _local_input("p-b", mode="batch", commit_sha="sha-X"))
        assert _calls.get("stamp") == [("p-b", "sha-X")]

    async def test_full_with_commit_sha_stamps_watermark(self) -> None:
        # full also produces the batch layers, so it sets the baseline too.
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _local_input("p-f", mode="full", commit_sha="sha-Y"))
        assert _calls.get("stamp") == [("p-f", "sha-Y")]

    async def test_hot_never_stamps(self) -> None:
        # hot doesn't compute L4-L10 → must NOT advance the batch watermark,
        # even with a commit_sha present.
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _local_input("p-h", mode="hot", commit_sha="sha-Z"))
        assert "stamp" not in _calls

    async def test_batch_without_commit_sha_still_stamps_for_freshness(self) -> None:
        # Git-less LOCAL projects have no head SHA, but a complete batch/full run
        # must STILL stamp so ``last_batch_at`` (the "Metrics as of X" freshness
        # banner) is set. The SHA is empty — reads as "never batched" to the
        # nightly dedup, which is fine (local projects are not nightly-swept).
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _local_input("p-nb", mode="batch"))
        assert _calls.get("stamp") == [("p-nb", "")]

    async def test_full_with_explicit_layers_does_not_stamp(self) -> None:
        # Partial full run (incremental layer subset) did NOT compute L4-L10 →
        # must NOT stamp, else the nightly dedup would false-skip and leave the
        # quality layers stale. Only a COMPLETE full run (layers=None) stamps.
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(
                env,
                _local_input(
                    "p-partial",
                    mode="full",
                    commit_sha="sha-P",
                    layers=["L1_structure", "L2_dependencies"],
                ),
            )
        assert "stamp" not in _calls
        # The partial analysis itself still ran (full activity dispatched).
        assert "full" in _calls


@workflow.defn(name="SyncBranchesWorkflow", sandboxed=False)
class SlowFakeBranchSync:
    """Stands in for the branch sweep, and takes long enough to still be running.

    ``sandboxed=False`` because it lives in a pytest module: the workflow sandbox re-imports
    the defining module per task, and re-importing a test module hangs on the plugin machinery.
    """

    @workflow.run
    async def run(self, inp: SyncBranchesInput) -> BranchSyncResult:
        # Real types again: Temporal decodes the input against this annotation, and `Any`
        # hands the workflow a raw dict.
        _refresh_requests.append(inp.project_id)
        # Long enough that the parent finishing first is the only way this test passes with
        # the child still RUNNING — which is exactly what "started and abandoned" means.
        await asyncio.sleep(3600)
        return BranchSyncResult()


def _repos_input(project_id: str) -> AnalyzeProjectInput:
    """A repos-mode analysis: the only shape that reaches the branch steps (ADR-046).

    Deliberately THREE repositories, one of them without a ``repository_id`` (AF-203). The
    single-repo version this used to be could not tell a fan-out apart from a loop that runs
    once, and it could not exercise the ``if r.repository_id`` filter at all — a repository
    the graph cannot address is exactly what step 2.6b must drop, and dropping it is the
    difference between a branch nobody can find and no branch at all.
    """
    return AnalyzeProjectInput(
        project_id=project_id,
        repository_url="/projects/legacy",
        languages=["python"],
        provider="local",
        repos=[
            RepoToPrepare(
                name="api", provider="local", repository_id="repo-1", branch="main",
            ),
            RepoToPrepare(
                name="web", provider="gitlab", repository_id="repo-2",
                branch="develop", provider_repo_id="42",
            ),
            # Registered in the project but not yet in `repositories` — the graph has no id
            # to scope its branches by, so the branch sweep must not be told about it.
            RepoToPrepare(name="docs", provider="local", repository_id="", branch="main"),
        ],
        repos_resolved=True,
        clone_user_id="user-1",
    )


@pytest.mark.asyncio
class TestTheRepositoryStepsOfAnAnalysis:
    """Steps 2.6b, 2.6c and 2.7's per-repo half, checked by effect (audit AF-203).

    These three only run when the caller resolved the project's repositories, and until now
    the only input this file could build was single-repo — so the steps were not failing,
    they were not RUNNING. The swallowed-step guard could not see them either: a step that is
    skipped logs nothing to swallow. What follows drives the ordinary runner with an ordinary
    repos-mode input and asserts what each step actually did.
    """

    async def test_the_analysis_never_writes_the_branch_graph_itself(self) -> None:
        """Step 2.6b is RETIRED (ADR-107): the analysis has no branch writer of its own.

        It used to run `sync_project_branches` inline and then, three steps later, start the
        sweep workflow — which runs the same activity. Two writers of one graph, seconds
        apart, both able to overlap the hourly schedule: the inline one did the work, the
        child did it again, and on a large repository neither finished. The child is the
        road that survives, because it is the one that refreshes the refs first, recomputes
        the overlays after, and leaves a row in the journal a person can read.

        Nothing is lost by dropping the inline call. Its one piece of judgement — send only
        repositories the graph can address — lives in the child's own resolver, which reads
        the same `repositories` rows from state-service and filters on `r.id`
        (`test_sync_branches.py::TestResolveReposToSync`). Reading it there is better: the
        resolver asks the authority, the inline step re-derived it from the analysis input.
        """
        _refresh_requests.clear()

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _repos_input("p-repos-sync"))

        assert "sync_branches" not in _calls, (
            "the analysis wrote the branch graph itself — that is the second writer "
            "ADR-107 removed"
        )
        # The control, and it is what makes the line above mean anything: "never called"
        # is also what a run that DIED before step 2.6b would show. The child request is
        # ordered three steps LATER, so seeing it proves the run passed through.
        assert _refresh_requests == ["p-repos-sync"]
        assert out.status == "completed"

    async def test_edge_versioning_stays_project_wide_in_repos_mode(self) -> None:
        """Step 2.6c is NOT repos-gated, and repos-mode must not narrow it.

        `branch` and `repo_id` empty is what "the project's own line" means to
        `version_project_edges`; filling either from the repository list would version a
        branch overlay instead of the project and quietly stop recording the main history.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _repos_input("p-repos-edges"))

        assert _calls["version_edges"][0] == ("p-repos-edges", True, "", "")

    async def test_every_addressable_repository_is_stamped_with_its_own_head(self) -> None:
        """Step 2.7's per-repo half — reached only by a repos-mode input.

        The head comes from what the prepare step actually checked out, not from the polled
        guess, so two repositories must be stamped with two different shas.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _repos_input("p-repos-stamp"))

        assert sorted(_calls["stamp_repo"]) == [("repo-1", "sha-api"), ("repo-2", "sha-web")]

    async def test_a_sweep_already_in_flight_costs_the_analysis_nothing(self) -> None:
        """The race the deterministic id exists for, driven rather than reasoned about.

        The hourly schedule and an analysis both want the project swept, and the sweep's id
        is `branch-sync-<project>` for exactly that reason: the second request finds the
        first already running. That must read as "somebody is already on it", not as a
        failure — an analysis whose own work is finished must not go red because the refresh
        it asked for was unnecessary.
        """
        _refresh_requests.clear()
        project_id = "p-sweep-already-running"

        async def _serve(w: Worker) -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await w.run()

        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client, task_queue=QUEUE,
                workflows=[AnalyzeProjectWorkflow, SlowFakeBranchSync],
                activities=_ALL_ACTIVITIES,
            )
            analysis_worker = Worker(
                env.client, task_queue=ANALYSIS_QUEUE,
                activities=[
                    fake_run_full_analysis,
                    fake_run_hot_analysis,
                    fake_run_batch_analysis,
                    fake_vectorize_project,
                    fake_get_enabled_external_sources,
                ],
            )
            tasks = [asyncio.create_task(_serve(w)) for w in (worker, analysis_worker)]
            try:
                # The schedule got there first.
                await env.client.start_workflow(
                    SlowFakeBranchSync.run,
                    SyncBranchesInput(project_id=project_id, user_id="scheduler"),
                    id=branch_sync_workflow_id(project_id),
                    task_queue=QUEUE,
                )
                out = await env.client.execute_workflow(
                    AnalyzeProjectWorkflow.run,
                    _repos_input(project_id),
                    id=f"test-analyze-busy-{project_id}",
                    task_queue=QUEUE,
                    execution_timeout=timedelta(seconds=_RUN_CEILING_SECONDS),
                )
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        assert out.status == "completed"
        # The sweep already in flight is the one that ran; the analysis added no second one.
        assert _refresh_requests == [project_id]


@pytest.mark.asyncio
class TestTheAnalysisAsksForTheOverlaysItJustInvalidated:
    """Step 2.6d (audit AF-63/AF-66).

    An analysis moves the BASE line, and a branch overlay is a difference FROM that base — so
    every overlay in the project is now measured against a commit that is no longer the base.
    Before AF-66 that was invisible; before this step the correction waited for somebody to
    press a button on the branches screen.
    """

    async def _run_with_child(self, project_id: str) -> WorkflowExecutionStatus | None:
        async def _serve(w: Worker) -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await w.run()

        async with await WorkflowEnvironment.start_time_skipping() as env:
            main_worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[AnalyzeProjectWorkflow, SlowFakeBranchSync],
                activities=_ALL_ACTIVITIES,
            )
            analysis_worker = Worker(
                env.client,
                task_queue=ANALYSIS_QUEUE,
                activities=[
                    fake_run_full_analysis,
                    fake_run_hot_analysis,
                    fake_run_batch_analysis,
                    fake_vectorize_project,
                    fake_get_enabled_external_sources,
                ],
            )
            tasks = [
                asyncio.create_task(_serve(main_worker)),
                asyncio.create_task(_serve(analysis_worker)),
            ]
            try:
                # Waiting for the parent with auto-skipping can advance the child's timer too.
                with env.auto_time_skipping_disabled():
                    await env.client.execute_workflow(
                        AnalyzeProjectWorkflow.run,
                        _repos_input(project_id),
                        id=f"test-analyze-refresh-{project_id}",
                        task_queue=QUEUE,
                        execution_timeout=timedelta(seconds=_RUN_CEILING_SECONDS),
                    )
                handle = env.client.get_workflow_handle(
                    branch_sync_workflow_id(project_id),
                )
                # The start event exists even if the worker has yet to run the child's first task.
                started = await anext(handle.fetch_history_events(page_size=1))
                child_input, = await env.client.data_converter.decode(
                    started.workflow_execution_started_event_attributes.input.payloads,
                    [SyncBranchesInput],
                )
                assert child_input.project_id == project_id
                return (await handle.describe()).status
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def test_the_refresh_is_requested_and_outlives_the_analysis(self) -> None:
        status = await self._run_with_child("p-refresh")

        # Still running: the analysis started the refresh and walked away. Waiting would add
        # one full branch analysis per stale branch to the run a person is watching.
        assert status == WorkflowExecutionStatus.RUNNING

    async def test_the_step_is_skipped_without_resolved_repositories(self) -> None:
        """The legacy single-repo path carries no ``repositories.id``, and the graph scopes
        branches by exactly that — a refresh there would sweep branches nothing can address."""
        _refresh_requests.clear()

        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _local_input("p-no-repos"))

        assert _refresh_requests == []
