"""Generate a golden Temporal workflow history for replay regression tests.

Runs ``AnalyzeProjectWorkflow`` against a time-skipping test environment with
every activity faked (deterministic canned results), then exports the
workflow's event history as JSON. The committed fixtures live in
``tests/unit/test_orchestrator/replay_histories/`` and are replayed offline
by ``test_workflow_replay.py`` — any change to the workflow's COMMAND
SEQUENCE (added / removed / reordered ``execute_activity``) on a path a
fixture covers fails that test, which is exactly how the 2026-07-08
nondeterminism incident (zombie analyses after a deploy) would have been
caught in CI.

Rules for fixtures:

* NEVER regenerate a fixture to make a failing replay test pass — the
  failure means in-flight production runs would break at deploy. Gate the
  change instead (branch on immutable workflow input, or
  ``workflow.patched``), then the old fixture keeps replaying.
* ADD a new fixture when a new input-gated path appears, generated from the
  code that introduced it.

The script resolves ``orchestrator_service`` through normal imports, so
running it with ``PYTHONPATH=<git-worktree>/services/orchestrator/src``
generates a fixture from a HISTORICAL release's workflow code — that is how
the legacy fixture reproducing the deployed release's histories was made.

Usage:
    uv run python scripts/gen-replay-history.py \
        --scenario legacy-full-forge --out tests/unit/test_orchestrator/\
replay_histories/analyze_legacy_full_forge.json
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from orchestrator_service.workflows.task_lifecycle import (
        TaskLifecycleInput,
    )

import orchestrator_service
import replay_described_commit
import replay_routed_scan
from ai_council_shared.agent_job_contract import ReviewGroupInput
from ai_council_shared.analysis_contract import VectorizeProjectInput
from orchestrator_service.activities.clone_repo import CloneOrPullResult
from orchestrator_service.activities.forge_credentials import (
    ForgeCredentialResult,
)
from orchestrator_service.activities.persist_clone_path import (
    PersistClonePathResult,
)
from orchestrator_service.activities.persist_forge_identity import (
    PersistForgeIdentityResult,
)
from orchestrator_service.activities.resolve_analyze_input import (
    ResolvedAnalyzeInput,
)
from orchestrator_service.analysis_request import AnalysisQueueInput, AnalysisRequestSpec, AnalyzeProjectInput
from orchestrator_service.workflows.analysis_queue import AnalysisQueueWorkflow
from orchestrator_service.workflows.analyze_project import (
    AnalyzeProjectOutput,
    AnalyzeProjectWorkflow,
)
from temporalio import activity, workflow
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

print(
    f"orchestrator_service resolved from: {orchestrator_service.__file__}",
    file=sys.stderr,
)

QUEUE = "replay-gen"
ANALYSIS_QUEUE = "ai-council-analysis"
SCAN_CLI_QUEUE = "ai-council-scan-cli"
SCAN_DOTNET_QUEUE = "ai-council-scan-dotnet"

# Two selections with scan="true" pin the risky Step 2.8 sequence: the
# pre-ADR-046 code minted ONE credential before the selections loop; a
# restructure that mints per selection shifts every later command slot.
_SELECTIONS = [
    {
        "source_id": "src-1", "project_key": "proj-key", "scan": "true",
        "flavor": "cli", "language": "python", "build_command": "",
    },
    {
        "source_id": "src-2", "project_key": "proj-key", "scan": "true",
        "flavor": "cli", "language": "python", "build_command": "",
    },
]

#: A C# selection: the scan is dispatched to the `dotnet` queue, where a broken
#: build degrades it onto the `cli` queue (see ``csharp-build-failure``).
_CSHARP_SELECTIONS = [
    {
        "source_id": "src-1", "project_key": "proj-key", "scan": "true",
        "flavor": "dotnet", "language": "csharp", "build_command": "",
        "scan_exclusions": "",
    },
]

#: What ``get_enabled_external_sources`` returns for the scenario being generated.
_ACTIVE_SELECTIONS: list[dict[str, str]] = list(_SELECTIONS)


@activity.defn(name="create_analysis_job")
async def fake_create_job(project_id: str) -> str:
    return "job-1"


@activity.defn(name="update_job_progress")
async def fake_update_progress(*args: object) -> None:
    return None


@activity.defn(name="get_forge_push_credential")
async def fake_get_forge_push_credential(
    user_id: str, provider: str, provider_repo_id: str, canonical_url: str = "",
) -> ForgeCredentialResult:
    """Mirrors the real activity's parameters, `canonical_url` included.

    It drifted once already: the fourth parameter was added to the activity and not here, and
    nothing noticed because the fixtures this script writes are COMMITTED — the generator only
    runs when somebody needs a new one, which was months later and in the middle of a
    different change. A fake that cannot accept what the workflow sends fails the run with
    `takes 3 positional arguments but 4 were given`, which reads as a defect in the change
    being made rather than in the tool being used to record it.
    """
    return ForgeCredentialResult(username="oauth2", token="tok")


@activity.defn(name="clone_or_pull_repo")
async def fake_clone_or_pull(
    project_id: str, canonical_url: str, branch: str,
    username: str, token: str,
) -> CloneOrPullResult:
    return CloneOrPullResult(
        local_clone_path=f"/clones/{project_id}", head_sha="a" * 40,
    )


@activity.defn(name="persist_local_clone_path")
async def fake_persist_clone_path(
    project_id: str, path: str,
) -> PersistClonePathResult:
    return PersistClonePathResult(persisted=True)


@activity.defn(name="persist_forge_identity")
async def fake_persist_forge_identity(*args: object) -> PersistForgeIdentityResult:
    return PersistForgeIdentityResult(persisted=True)


@activity.defn(name="parse_project")
async def fake_parse(
    project_id: str, repository_url: str, languages: list[str],
) -> dict[str, Any]:
    return {
        "success": True, "project_id": project_id,
        "project_path": repository_url, "file_count": 2, "errors": [],
    }


@activity.defn(name="run_full_analysis")
async def fake_run_full_analysis(*args: object) -> dict[str, Any]:
    return {"layers_completed": ["L1"], "errors": [], "stats": {}}


@activity.defn(name="rebind_conventions")
async def fake_rebind_conventions(project_id: str) -> None:
    return None


@activity.defn(name="rebind_knowledge")
async def fake_rebind_knowledge(project_id: str) -> None:
    return None


@activity.defn(name="set_project_last_batch_sha")
async def fake_set_last_batch_sha(project_id: str, sha: str) -> bool:
    return True


@activity.defn(name="set_repository_batch_sha")
async def fake_set_repository_batch_sha(repository_id: str, sha: str) -> bool:
    return True


@activity.defn(name="update_repository_default_branch")
async def fake_update_repo_default_branch(
    repository_id: str, branch: str,
) -> bool:
    return True


@activity.defn(name="get_enabled_external_sources")
async def fake_get_enabled_external_sources(*args: object) -> list[dict[str, str]]:
    # Takes whatever the workflow sends: this tree sends one versioned
    # ``ExternalSourceSelectionInput`` (AF-254), a worktree of an older release sends
    # ``project_id, project_path, repo_dirs``. A fixed signature matched only one of them,
    # and a mismatch does NOT fail loudly: the activity raises TypeError, the workflow
    # swallows it ("Resolving external analysis sources failed (non-critical)") and records
    # a fixture with NO scan and NO pull — which is what the three-argument signature did to
    # every analyze fixture generated from this tree after AF-254, until 2026-09-30.
    # ``_assert_external_phase_recorded`` now refuses such a history.
    del args
    return _ACTIVE_SELECTIONS


@activity.defn(name="run_sonarqube_scan")
async def fake_run_sonarqube_scan(*args: object) -> dict[str, Any]:
    return {"success": True}


@activity.defn(name="run_sonarqube_scan")
async def fake_run_sonarqube_scan_fails(*args: object) -> dict[str, Any]:
    """A scan against a non-operational SonarQube (the 2026-07-11 incident).

    Every other fixture's activities SUCCEED, so Step 2.8's error-collection
    branches never execute during replay and CI cannot prove they schedule no
    extra command. This fake makes them fire.
    """
    raise ApplicationError(
        "SonarQube at http://sonarqube:9000 is not operational "
        "(status=DB_MIGRATION_NEEDED, version=26.7.0.124771). "
        "See docs/troubleshooting.md §32.",
        non_retryable=True,
    )


def _describe_scan_worker_fake(flavor: str) -> Callable[..., object]:
    """The scan-worker version probe (``SCAN_WORKER_PREFLIGHT_PATCH``) for one scan queue.

    Without it every scan of a fixture generated from this tree fails its probe — named as a
    stale worker — and the history pins a failure path rather than the scan. The version is the
    one these scenarios' selections are scanned under (``source_scan.legacy_scan_route``), written
    as a number so that a worktree of any release can run the fake.
    """

    @activity.defn(name="describe_scan_worker")
    async def describe_scan_worker() -> dict[str, object]:
        return {"flavor": flavor, "contract_version": 1}

    return describe_scan_worker


@activity.defn(name="run_sonarqube_scan")
async def fake_run_sonarqube_scan_build_fails(*args: object) -> dict[str, Any]:
    """A C# scan whose BUILD failed — the one failure that DEGRADES, not dies.

    The workflow re-runs the unit on the source-text ``cli`` queue so the repo
    keeps its non-C# findings, which SCHEDULES AN EXTRA COMMAND between the scan
    and the pull. That new sequence needs its own pinned history: no pre-existing
    fixture can carry it (the type didn't exist), and no other fixture would catch
    a future edit that breaks it.

    ``type="ScanBuildError"`` is what Temporal's default failure converter stamps
    on the scan-service exception of the same name (raised by the build step only).
    """
    raise ApplicationError(
        "dotnet build exited 1: Models/User.cs(7,2): error CS0246: "
        "The type or namespace name 'TableAttribute' could not be found",
        type="ScanBuildError",
        non_retryable=True,
    )


@activity.defn(name="run_external_analysis")
async def fake_run_external_analysis(*args: object) -> dict[str, Any]:
    return {"success": True}


@activity.defn(name="vectorize_project")
async def fake_vectorize_project(job: VectorizeProjectInput) -> dict[str, Any]:
    """Takes the REAL input type, as `test_analyze_project_modes.py`'s fake does.

    It took a bare `project_id: str` — the shape from before AF-254 — so every run through
    this generator recorded `Failed decoding arguments` and finished `completed_with_errors`.
    Same drift as the credential fake above, same cause: the fixtures are committed, so
    nothing executes this file between the day an activity changes and the day somebody needs
    a new fixture.
    """
    return {"vectors": 0, "duration_seconds": 0.0}


@activity.defn(name="publish_event")
async def fake_publish_event(
    project_id: str, status: str, errors: list[str],
) -> None:
    return None


_ORCHESTRATOR_FAKES = [
    fake_create_job,
    fake_update_progress,
    fake_get_forge_push_credential,
    fake_clone_or_pull,
    fake_persist_clone_path,
    fake_persist_forge_identity,
    fake_parse,
    fake_rebind_conventions,
    fake_rebind_knowledge,
    fake_set_last_batch_sha,
    fake_set_repository_batch_sha,
    fake_update_repo_default_branch,
    fake_publish_event,
]

_ANALYSIS_FAKES = [
    fake_run_full_analysis,
    fake_get_enabled_external_sources,
    fake_run_external_analysis,
    fake_vectorize_project,
]


def _prepare_root_fake() -> Callable[..., object]:
    """Build the multi-repo prepare fake lazily.

    ``prepare_project_root`` (and its result types) only exist in ADR-046
    code — importing at module level would break generation from a
    pre-ADR-046 worktree, which only needs the legacy scenario.
    """
    from orchestrator_service.activities.prepare_project_root import (
        PreparedRepo,
        PrepareProjectRootResult,
    )

    # ``specs``/return are loosely annotated on purpose: the real types are
    # imported lazily (absent in pre-ADR-046 worktrees), so they are not in
    # this module's globals and ``get_type_hints`` on the fake would fail.
    # Decoding on the workflow side uses the WORKFLOW's own hints anyway.
    @activity.defn(name="prepare_project_root")
    async def fake_prepare_project_root(
        project_id: str, specs: list[dict[str, str]], project_name: str,
    ) -> object:
        return PrepareProjectRootResult(
            project_root=f"/clones/{project_id}",
            repos=[
                PreparedRepo(
                    name=s["name"],
                    path=f"/clones/{project_id}/{s['name']}",
                    head_sha="b" * 40,
                )
                for s in specs
            ],
        )

    return fake_prepare_project_root


# ---------------------------------------------------------------------------
# TaskLifecycleWorkflow scenarios (imported lazily — the workflow module and
# its result dataclasses exist on historical worktrees too, but keeping the
# analyze path importable alone preserves generation from very old trees).
# ---------------------------------------------------------------------------


def _task_lifecycle_fakes(*, fail_run_prompt: bool = False) -> list[Any]:
    """Fake activities for a task-lifecycle run.

    ``fail_run_prompt``: make the RunPrompt dispatch fail non-retryably, the
    way a real "no agent connected" / dispatch-timeout does. Every other
    fixture's dispatches succeed, so the failure branch of
    ``_dispatch_run_prompt`` never executes during their replay.
    """
    from orchestrator_service.activities.dispatch_agent import (
        DispatchToAgentResult,
    )
    from orchestrator_service.activities.update_task import (
        UpdateTaskStateResult,
    )

# Return annotations are ``object`` on purpose: the concrete result types
    # are imported lazily, so they are not in module globals and
    # ``get_type_hints`` on the fakes would fail (decoding uses the
    # WORKFLOW's own hints anyway).
    @activity.defn(name="update_task_state")
    async def fake_update_task_state(
        task_id: str,
        status: str = "",
        base_commit: str = "",
        stand_path: str = "",
        error_message: str = "",
        repo_state_json: str = "",
    ) -> object:
        return UpdateTaskStateResult(
            task_id=task_id,
            status=status,
            base_commit=base_commit or "d" * 40,
            stand_path=stand_path or f"/agent/stands/{task_id}",
        )

    @activity.defn(name="dispatch_to_agent")
    async def fake_dispatch_to_agent(
        vm_id: str, rpc_request_json: str, timeout_seconds: int = 0,
    ) -> object:
        request = json.loads(rpc_request_json)
        if fail_run_prompt and (
            request.get("runPrompt") or request.get("run_prompt")
        ):
            raise ApplicationError(
                "no agent connected for vm_id=vm-1",
                type="AgentUnreachable",
                non_retryable=True,
            )
        clone = request.get("cloneRepo") or request.get("clone_repo") or {}
        task_id = clone.get("taskId") or clone.get("task_id") or "task-1"
        stand = f"/agent/stands/task-{task_id}"
        if clone.get("repos"):
            # Multi-repo prepare: per-repo results under repoResults.
            body: dict[str, Any] = {
                "standPath": stand,
                "repoResults": [
                    {
                        "name": spec.get("name", ""),
                        "headSha": "e" * 40,
                        "baseBranchUsed": spec.get("baseBranch")
                        or spec.get("base_branch") or "main",
                        "error": "",
                    }
                    for spec in clone["repos"]
                ],
            }
        else:
            body = {"standPath": stand, "headSha": "e" * 40}
        return DispatchToAgentResult(
            rpc_response_json=json.dumps({"cloneRepo": body}),
            error="",
        )

    return [
        fake_update_task_state,
        fake_dispatch_to_agent,
        fake_get_forge_push_credential,
    ]


def _build_task_lifecycle_input(scenario: str) -> TaskLifecycleInput:
    from orchestrator_service.workflows.task_lifecycle import (
        TaskLifecycleInput,
    )

    base: dict[str, Any] = {
        "task_id": "task-1",
        "vm_id": "vm-1",
        "canonical_url": "https://gl.example.test/group/proj.git",
        "branch": "task/feature-x",
        "base_branch": "main",
        "user_id": "user-1",
        "provider": "gitlab",
        "provider_repo_id": "42",
        "project_name": "Proj",
        "project_id": "proj-1",
    }
    if scenario in ("task-lifecycle-forge", "task-lifecycle-prompt-failure"):
        return TaskLifecycleInput(**base)
    from orchestrator_service.workflows.task_lifecycle import TaskRepoSpec
    return TaskLifecycleInput(
        **base,
        project_display_name="Proj",
        repos=[
            TaskRepoSpec(
                name="alpha", provider="gitlab",
                canonical_url="https://gl.example.test/group/alpha.git",
                provider_repo_id="42", default_branch="main",
                repository_id="repo-alpha",
            ),
            TaskRepoSpec(
                name="beta", provider="gitlab",
                canonical_url="https://gl.example.test/group/beta.git",
                provider_repo_id="43", default_branch="main",
                repository_id="repo-beta",
            ),
        ],
    )


async def _scheduled_activity_inputs(handle: Any) -> list[tuple[str, str]]:  # noqa: ANN401
    """(activity name, raw JSON input) for every activity the run scheduled.

    Reads the live history rather than a workflow query — the workflow exposes
    none, and the generator must work against HISTORICAL worktrees where any
    query it relied on might not exist yet.
    """
    history = await handle.fetch_history()
    scheduled: list[tuple[str, str]] = []
    for event in history.events:
        attrs = event.activity_task_scheduled_event_attributes
        if not attrs.activity_type.name:
            continue
        # Each positional activity arg is its OWN payload — join them all, or a
        # predicate looking at arg 2 (``status``) would only ever see arg 1.
        raw = " ".join(p.data.decode() for p in attrs.input.payloads)
        scheduled.append((attrs.activity_type.name, raw))
    return scheduled


async def _await_history(
    handle: Any,  # noqa: ANN401
    predicate: Callable[[list[tuple[str, str]]], bool],
    what: str,
) -> None:
    for _ in range(600):
        if predicate(await _scheduled_activity_inputs(handle)):
            return
        await asyncio.sleep(0.05)
    raise SystemExit(f"fixture generation timed out waiting for {what}")


async def _await_task_active(handle: Any) -> None:  # noqa: ANN401
    """Wait until the clone finished and the workspace accepts prompts.

    ``submit_user_prompt`` is deliberately NOT sticky — a prompt signalled
    before the clone resolves is dropped — so the fixture has to wait.
    """
    await _await_history(
        handle,
        lambda sched: any(
            name == "update_task_state" and '"active"' in raw
            for name, raw in sched
        ),
        "the task to reach 'active'",
    )


async def _await_prompt_settled(handle: Any) -> None:  # noqa: ANN401
    """Wait until the RunPrompt dispatch has been attempted."""
    await _await_history(
        handle,
        lambda sched: any(
            name == "dispatch_to_agent" and "runPrompt" in raw
            for name, raw in sched
        ),
        "the RunPrompt dispatch",
    )
    # Let the failure propagate through the workflow's except branch before the
    # lifecycle signals below move the state machine on.
    await asyncio.sleep(0.5)


async def _generate_task_lifecycle(scenario: str, out: Path) -> None:
    """Drive a task through its full happy path: clone → active →
    submitted → completed → archived, advancing with the same signals the
    api-gateway / MR-poll sweep send in production."""
    from orchestrator_service.workflows.task_lifecycle import (
        TaskLifecycleWorkflow,
    )

    inp = _build_task_lifecycle_input(scenario)
    prompt_failure = scenario == "task-lifecycle-prompt-failure"

    async def _serve(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE,
            workflows=[TaskLifecycleWorkflow],
            activities=_task_lifecycle_fakes(fail_run_prompt=prompt_failure),
        )
        serve_task = asyncio.create_task(_serve(worker))
        try:
            handle = await env.client.start_workflow(
                TaskLifecycleWorkflow.run, inp,
                id=f"replay-fixture-{scenario}", task_queue=QUEUE,
            )
            if prompt_failure:
                # Drive a real chat turn whose dispatch fails, so the history
                # records the branch that used to schedule NOTHING. Generated
                # from the PRE-patch worktree, this is the skew history the
                # ``run-prompt-dispatch-terminalizes`` gate exists for.
                await _await_task_active(handle)
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-1", "hello", [], "", "claude-code", "", ""],
                )
                await _await_prompt_settled(handle)
            # Sticky flags: signals sent early are honoured when the
            # workflow reaches the matching wait — same as production,
            # where a signal may race the state machine.
            await handle.signal(TaskLifecycleWorkflow.mr_created)
            await handle.signal(TaskLifecycleWorkflow.mr_merged)
            await handle.signal(TaskLifecycleWorkflow.archive_confirmed)
            result = await handle.result()
            print(
                f"workflow finished: final_status={result.final_status}",
                file=sys.stderr,
            )
            if result.final_status != "archived":
                raise SystemExit(
                    "fixture run must reach 'archived', got "
                    f"{result.final_status} (abandoned={result.abandoned})"
                )
            history = await handle.fetch_history()
        finally:
            serve_task.cancel()
            await asyncio.gather(serve_task, return_exceptions=True)

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))
    print(f"wrote {out}", file=sys.stderr)


def _build_input(scenario: str) -> AnalyzeProjectInput:
    base: dict[str, Any] = {
        "project_id": "proj-1",
        "repository_url": "",
        "languages": ["python"],
        "job_id": "job-1",
        "mode": "full",
        "commit_sha": "c" * 40,
        "provider": "gitlab",
        "canonical_url": "https://gl.example.test/group/proj.git",
        "default_branch": "main",
        "clone_user_id": "user-1",
        "provider_project_id": "42",
    }
    # Same input as the legacy run — the SCAN ACTIVITY is what differs
    # (``legacy-scan-failure`` fails it), which is the point: the error-collection
    # path must schedule exactly the same commands as the happy one.
    if scenario in (
        "legacy-full-forge", "legacy-scan-failure", "csharp-build-failure", *replay_routed_scan.SCENARIOS,
    ):
        return AnalyzeProjectInput(**base)
    if scenario.startswith("multirepo-full"):
        from orchestrator_service.activities.prepare_project_root import (
            RepoToPrepare,
        )
        return AnalyzeProjectInput(
            **base,
            repos_resolved=True,
            project_name="Proj",
            repos=[
                RepoToPrepare(
                    name="alpha", provider="gitlab",
                    canonical_url="https://gl.example.test/group/alpha.git",
                    branch="main", provider_repo_id="42",
                    repository_id="repo-alpha",
                ),
                RepoToPrepare(
                    name="beta", provider="gitlab",
                    canonical_url="https://gl.example.test/group/beta.git",
                    branch="main", provider_repo_id="43",
                    repository_id="repo-beta",
                ),
            ],
        )
    raise SystemExit(f"unknown scenario: {scenario}")


_child_done = asyncio.Event()


@activity.defn(name="resolve_analyze_input")
async def fake_resolve_analyze_input(
    spec: AnalysisRequestSpec,
) -> ResolvedAnalyzeInput:
    return ResolvedAnalyzeInput(
        input=AnalyzeProjectInput(
            project_id=spec.project_id,
            repository_url="",
            job_id=spec.job_id,
            mode=spec.mode,
            repos_resolved=True,
        ),
    )


# Held so the coalescing scenario can be driven with no sleeps and no guessing: while
# `_hold_child[0]` is on, the first child parks INSIDE this activity, which is exactly the
# window the queue is in when one request is draining and the next is waiting.
_hold_child = [False]
_release_child = asyncio.Event()


@activity.defn(name="record_child_done")
async def fake_record_child_done() -> None:
    _child_done.set()
    if _hold_child[0]:
        await _release_child.wait()


@workflow.defn(name="AnalyzeProjectWorkflow")
class FakeAnalyzeForQueue:
    """Stand-in child so the queue's drain completes during generation."""

    @workflow.run
    async def run(self, inp: AnalyzeProjectInput) -> AnalyzeProjectOutput:
        await workflow.execute_activity(
            "record_child_done",
            start_to_close_timeout=timedelta(seconds=10),
        )
        return AnalyzeProjectOutput(
            project_id=inp.project_id, status="completed",
            layers_completed=[], errors=[],
        )


async def _generate_analysis_queue(out: Path, *, coalesce: bool = False) -> None:
    """Fixture for the per-project analysis queue (ADR-047).

    The queue is IMMORTAL — it never returns, it only ``continue_as_new``s — so
    unlike the other scenarios we cannot await a result. We drive one full drain
    (signal → resolve → mark running → child analysis), wait for the child to
    finish, then terminate and export the history.

    This fixture is not optional. The queue deliberately keeps Temporal's
    default infinite retry (it is long-lived and holds user requests), so a
    nondeterministic edit to its drain loop would not fail fast — it would
    silently zombie the queue at ~1 workflow task/min, the exact shape of the
    2026-07-08 incident. This history is the CI guard against that.

    ``coalesce`` drives the second history, for the ``analysis-queue-coalesce`` patch: a
    request covered by the one already waiting is marked ``cancelled``, which is an extra
    ``update_job_progress`` command in the enqueue handler — a command-sequence change, so it
    needs its own recorded history. The drain fixture is NOT regenerated: recorded before the
    patch existed, it carries no marker, and replaying it is what proves the old branch still
    holds for every queue in flight at deploy time.
    """
    async def _serve(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    _child_done.clear()
    _release_child.clear()
    _hold_child[0] = coalesce
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE,
            workflows=[AnalysisQueueWorkflow, FakeAnalyzeForQueue],
            activities=[
                fake_resolve_analyze_input,
                fake_update_progress,
                fake_record_child_done,
            ],
        )
        task = asyncio.create_task(_serve(worker))
        try:
            handle = await env.client.start_workflow(
                AnalysisQueueWorkflow.run,
                AnalysisQueueInput(project_id="proj-1"),
                id="replay-fixture-analysis-queue",
                task_queue=QUEUE,
            )
            await handle.signal(
                AnalysisQueueWorkflow.enqueue,
                AnalysisRequestSpec(
                    project_id="proj-1", job_id="job-1", request_key="job-1",
                ),
            )
            await asyncio.wait_for(_child_done.wait(), timeout=30)
            if coalesce:
                # job-1 is parked inside its child's activity, so it has LEFT `_pending`:
                # job-2 waits, and job-3 — the same whole-project request — is covered by it.
                # Waiting on the child rather than sleeping is what makes that ordering a
                # fact of the run instead of a hope about scheduling.
                for job_id in ("job-2", "job-3"):
                    await handle.signal(
                        AnalysisQueueWorkflow.enqueue,
                        AnalysisRequestSpec(
                            project_id="proj-1", job_id=job_id, request_key=job_id,
                        ),
                    )
                await asyncio.sleep(1.0)
                _child_done.clear()
                _hold_child[0] = False
                _release_child.set()
                # job-1 finishes, the queue drains job-2, and its child reports in.
                await asyncio.wait_for(_child_done.wait(), timeout=30)
            # Let the queue record the child's completion before we snapshot.
            await asyncio.sleep(1.0)
            history = await handle.fetch_history()
            await handle.terminate()
        finally:
            _hold_child[0] = False
            _release_child.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # The scenario is asserted, not assumed: a history generated from code that does not
    # coalesce would be a fixture proving the opposite of its name.
    #
    # Only the COVERED mark is asserted in both directions. The patch marker is not: on current
    # code every new execution records it, drain scenario included, because `workflow.patched`
    # marks the branch it took. The committed `analysis_queue_drain.json` is marker-free
    # because it was recorded before the patch existed — which is exactly what makes it the
    # load-bearing half, and exactly why it must never be regenerated.
    # Imported HERE, not at module level. This script's documented way of pinning a
    # HISTORICAL release's behaviour is to run it with that release's source on
    # PYTHONPATH — and a module-level import of a constant the release predates breaks
    # EVERY scenario, including ones that never touch the queue. Measured 2026-09-18:
    # recording the pre-ADR-107 analysis history died on `COALESCE_PATCH`, a constant
    # belonging to a different change entirely.
    from orchestrator_service.workflows.analysis_queue import COALESCE_PATCH

    marked = _history_carries_marker(history, COALESCE_PATCH)
    covered = _history_mentions(history, "covered by queued job")
    print(f"marker={marked} covered={covered}", file=sys.stderr)
    if covered != coalesce or (coalesce and not marked):
        raise SystemExit(
            f"this code does not produce the {'coalescing' if coalesce else 'drain'} "
            f"history: patch marker {'present' if marked else 'absent'}, "
            f"covered mark {'present' if covered else 'absent'}",
        )

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))
    print(f"wrote {out}", file=sys.stderr)


async def _generate_knowledge_review(out: Path, *, scenario: str) -> None:  # noqa: C901, PLR0912, PLR0915
    """One knowledge-review run over one task whose verdict marks its entry (KC-2.19).

    ``knowledge-review-tasks`` is a live run: a code task checked on an older commit, its diff
    staged before the bodies, its verdict marking the entry outdated and the project's second
    opinion finding it holds — two jobs, the mark held for a person. Recorded with the patches
    still ``workflow.patched`` (KC-2.18, KC-2.19), it is the history of every run in flight when
    KC-2.21 deprecated them, and it goes red if the run's road changes under it.

    ``knowledge-review-calibration`` is a calibration's run (R-KR-20) on the same road: a pair task
    whose verdict says the entry is replaced, probes leased and recorded through activities of their
    own, every token minted blind, the second opinion confirming the mark. Recorded from the code
    after KC-2.21, it carries the deprecated markers.

    Each record type is built from the fields the imported code declares, so the same scenario
    runs against the code before the change and after it.
    """
    import dataclasses

    from ai_council_shared.agent_job_contract import (
        AGENT_JOB_QUEUE,
        KNOWLEDGE_REVIEW_ANSWERED,
        KnowledgeReviewInput,
        KnowledgeReviewItem,
        KnowledgeReviewOutcome,
        KnowledgeReviewVerdict,
    )
    from ai_council_shared.knowledge_review import REPLACED_BY
    from orchestrator_service.activities import knowledge_review as steps
    from orchestrator_service.workflows.knowledge_review import (
        KnowledgeReviewRunInput,
        KnowledgeReviewRunWorkflow,
    )

    def build(cls: type, **values: Any) -> Any:  # noqa: ANN401
        names = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in values.items() if k in names})

    pid = "11111111-2222-3333-4444-555555555555"
    calibration = scenario == "calibration"
    item = build(
        KnowledgeReviewItem,
        request_fqn=f"{pid}::claim-review/x", entry_fqn=f"{pid}::knowledge/note/x",
        entry_title="title x", entry_type="note", entry_hash="h1", current_hash="h1",
        content_chars=30, reasons=["resembles"] if calibration else ["code_changed"],
        task="pair" if calibration else "code", from_commit="" if calibration else "c-old",
        other_entry_fqn=f"{pid}::knowledge/decision/newer" if calibration else "",
        other_content_chars=30 if calibration else 0,
    )

    def pair_verdict() -> KnowledgeReviewVerdict:
        """A pair task's verdict as the worker stores it (KC-2.19): the entry is replaced."""
        answer = json.dumps({
            "form": "pair", "entry_fqn": item.entry_fqn, "other_entry_fqn": item.other_entry_fqn,
            "task": "1", "outcome": "reviewed", "reason": "", "kind": "decision",
            "still_holds": "", "divergence": "", "relation": REPLACED_BY, "what": "",
            "grounds": [{"source": "other", "ref": "", "quote": "q"}], "checked_symbols": [],
        }, sort_keys=True)
        return KnowledgeReviewVerdict(
            request_fqn=item.request_fqn, entry_fqn=item.entry_fqn,
            outcome=KNOWLEDGE_REVIEW_ANSWERED, answer_json=answer,
        )

    def task_verdict(*, outdated: bool) -> KnowledgeReviewVerdict:
        """A code task's verdict as the worker stores it (KC-2.19): the entry outdated, or holding."""
        answer = json.dumps({
            "form": "code", "entry_fqn": item.entry_fqn, "other_entry_fqn": "", "task": "1",
            "outcome": "reviewed", "reason": "", "kind": "code_description",
            "still_holds": "no" if outdated else "yes",
            "divergence": "direct_contradiction" if outdated else "", "relation": "",
            "what": "f adds two now" if outdated else "",
            "grounds": [{"source": "diff", "ref": "", "quote": "+    return x + 2"}], "checked_symbols": [],
        }, sort_keys=True)
        return KnowledgeReviewVerdict(
            request_fqn=item.request_fqn, entry_fqn=item.entry_fqn,
            outcome=KNOWLEDGE_REVIEW_ANSWERED, answer_json=answer,
        )

    answers = {
        "m-asked": (["claude-sonnet-5"], pair_verdict() if calibration else task_verdict(outdated=True)),
        "opus": (["claude-opus-5-5"], pair_verdict() if calibration else task_verdict(outdated=False)),
    }

    leased_with: list[list[Any]] = []

    # The daily budget is the lease's fifth argument since KC-2.18; the code before it sends four.
    @activity.defn(name="lease_knowledge_reviews")
    async def lease(
        project_id: str, run_id: str, limit: int, lease_seconds: int, daily_budget: int | None = None,
    ) -> Any:  # noqa: ANN401
        leased_with.append([limit, lease_seconds, daily_budget])
        return build(
            steps.KnowledgeReviewLease, run_id=run_id, line_fqn=f"{project_id}::branch/r/main",
            repo_id="r", branch="main", checkout_sha="c-main", lease_until="later",
            items=[item], checkout_committed_at="2026-09-29T17:00:36Z",
        )

    @activity.defn(name="resolve_review_identity")
    async def identity(project_id: str, repo_id: str) -> dict[str, str]:
        del project_id, repo_id
        return {
            "remote": "https://forge/x.git", "remote_reason": "", "remote_next_step": "",
            "provider": "gitlab", "provider_repo_id": "7", "owner_id": "owner-1",
            "owner_role": "admin", "company_id": "co-1", "unknown_reason": "",
        }

    @activity.defn(name="resolve_review_bases")
    async def bases(
        project_id: str, repo_id: str, remote: str, wanted: list[str], owner_id: str = "",
        provider: str = "", provider_repo_id: str = "", fork_of: list[str] | None = None,
    ) -> dict[str, Any]:
        del project_id, repo_id, remote, owner_id, provider, provider_repo_id, fork_of
        return {
            "resolvable": sorted(set(wanted)), "unresolved_reason": "", "unreadable_reason": "",
            "credential_reason": "", "deepened": False,
        }

    @activity.defn(name="stand_up_review_checkout")
    async def checkout(
        project_id: str, repo_id: str, sha: str, name: str, hold_seconds: float,
    ) -> dict[str, str]:
        del project_id, repo_id, sha, name, hold_seconds
        return {"reason": ""}

    @activity.defn(name="stage_knowledge_review_bodies")
    async def stage(project_id: str, run_id: str, entry_fqns: list[str]) -> Any:  # noqa: ANN401
        del project_id, run_id
        return steps.StagedBodies(bodies=[
            build(
                steps.StagedBody, entry_fqn=fqn, body_ref=f"{i}.md", content_hash="read-x",
                chars=30, written_at="2026-09-20T08:00:00+00:00",
            )
            for i, fqn in enumerate(entry_fqns)
        ])

    @activity.defn(name="mint_knowledge_review_token")
    async def mint(owner_id: str, company_id: str, branch: str, ttl_seconds: int) -> str:
        del owner_id, company_id, branch, ttl_seconds
        return "reviewer-token"

    # A calibration's run (R-KR-20) takes its probes and mints its tokens through activities of
    # its own; registering them changes nothing for the code before them, which never asks.
    @activity.defn(name="lease_knowledge_review_probes")
    async def lease_probes(
        project_id: str, run_id: str, limit: int, lease_seconds: int, daily_budget: int | None = None,
    ) -> Any:  # noqa: ANN401
        return await lease(project_id, run_id, limit, lease_seconds, daily_budget)

    @activity.defn(name="mint_blind_knowledge_review_token")
    async def mint_blind(owner_id: str, company_id: str, branch: str, ttl_seconds: int) -> str:
        del owner_id, company_id, branch, ttl_seconds
        return "blind-reviewer-token"

    # A code task's diff (KC-2.19), staged before the bodies. The code before it never asks, so the
    # fake exists only where the step does.
    evidence_fakes: list[Any] = []
    if hasattr(steps, "stage_knowledge_review_evidence"):
        async def stage_evidence(project_id, run_id, repo_id, to_commit, asks):  # noqa: ANN001, ANN202 — typed below
            del project_id, run_id, repo_id, to_commit
            return steps.StagedEvidences(evidence=[
                steps.StagedEvidence(request_fqn=ask.request_fqn, evidence_ref=f"{i}.diff")
                for i, ask in enumerate(asks)
            ])

        # Set before the decorator reads them: the decoder hands the step what the hints name.
        stage_evidence.__annotations__ = {
            "project_id": str, "run_id": str, "repo_id": str, "to_commit": str,
            "asks": list[steps.EvidenceAsk], "return": steps.StagedEvidences,
        }
        evidence_fakes.append(activity.defn(name="stage_knowledge_review_evidence")(stage_evidence))

    # The project's knowledge reviewer (R-KR-38), read by the run itself. The code before it has
    # no such record and never asks, so the fake exists only where the record does.
    reviewer_fakes: list[Any] = []
    if hasattr(steps, "KnowledgeReviewer"):
        @activity.defn(name="knowledge_reviewer_of")
        async def reviewer_of(project_id: str) -> Any:  # noqa: ANN401
            del project_id
            # The rest of the record exists only in the code where the project controls its review
            # (KC-2.18); `build` drops what the imported code does not declare.
            return build(
                steps.KnowledgeReviewer, model="m-asked", unusable="", enabled=True,
                second_opinion="opus", daily_budget=5,
            )

        reviewer_fakes.append(reviewer_of)

    async def run_job(job_input):  # noqa: ANN001, ANN202 — typed below, as the decoder reads it
        by, answer = answers[job_input.model]
        return KnowledgeReviewOutcome(verdicts=[answer], answered_by=list(by))

    async def record_outcomes(project_id, run_id, outcomes):  # noqa: ANN001, ANN202 — typed below
        del project_id, run_id
        return steps.KnowledgeReviewRecordReport(
            answered=sum(o.kind == KNOWLEDGE_REVIEW_ANSWERED for o in outcomes),
        )

    # The decoder reads these hints off the function, against the module's globals; the types
    # are imported here, from whichever code the fixture is recorded from, so they are set as
    # objects rather than names.
    run_job.__annotations__ = {"job_input": KnowledgeReviewInput, "return": KnowledgeReviewOutcome}
    record_outcomes.__annotations__ = {
        "project_id": str, "run_id": str, "outcomes": list[steps.KnowledgeReviewOutcomeRecord],
        "return": steps.KnowledgeReviewRecordReport,
    }
    job = activity.defn(name="run_knowledge_review")(run_job)
    record = activity.defn(name="record_knowledge_review")(record_outcomes)

    async def record_probe_outcomes(project_id, run_id, outcomes):  # noqa: ANN001, ANN202 — typed below
        return await record_outcomes(project_id, run_id, outcomes)

    record_probe_outcomes.__annotations__ = dict(record_outcomes.__annotations__)
    record_probes = activity.defn(name="record_knowledge_review_probes")(record_probe_outcomes)

    @activity.defn(name="report_knowledge_review_impediments")
    async def report(impediments: Any) -> int:  # noqa: ANN401
        del impediments
        return 1

    @activity.defn(name="drop_knowledge_review_material")
    async def drop(project_id: str, run_id: str) -> None:
        del project_id, run_id

    @activity.defn(name="release_review_checkout")
    async def release(project_id: str, repo_id: str, name: str) -> bool:
        del project_id, repo_id, name
        return True

    fakes = [
        lease, identity, bases, checkout, stage, mint, job, record, report, drop, release,
        lease_probes, mint_blind, record_probes, *reviewer_fakes, *evidence_fakes,
    ]
    async def _serve(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        workers = [
            Worker(env.client, task_queue=QUEUE, workflows=[KnowledgeReviewRunWorkflow],
                   activities=fakes),
            Worker(env.client, task_queue=AGENT_JOB_QUEUE, activities=fakes),
        ]
        tasks = [asyncio.create_task(_serve(w)) for w in workers]
        try:
            handle = await env.client.start_workflow(
                KnowledgeReviewRunWorkflow.run,
                KnowledgeReviewRunInput(project_id=pid, limit=1, probes=calibration),
                id=(
                    f"knowledge-review-calibration-{pid}" if calibration
                    else f"knowledge-review-{pid}-0"
                ),
                task_queue=QUEUE,
            )
            result = await handle.result()
            history = await handle.fetch_history()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    raw = json.dumps(history.to_json_dict(), sort_keys=True)
    jobs = raw.count('"run_knowledge_review"')
    marked = _history_carries_marker(history, "knowledge-review-confirmation")
    controlled = _history_carries_marker(history, "knowledge-review-project-controls")
    evidenced = _history_carries_marker(history, "knowledge-review-task-evidence")
    staged_diff = '"stage_knowledge_review_evidence"' in raw
    asked_reviewer = '"knowledge_reviewer_of"' in raw
    probed = '"lease_knowledge_review_probes"' in raw and '"record_knowledge_review_probes"' in raw
    blind = raw.count('"mint_blind_knowledge_review_token"')
    print(
        f"workflow finished: answered={result.answered} jobs={jobs} marker={marked} "
        f"reviewer-read={asked_reviewer} probes={probed} blind={blind} "
        f"controls-marker={controlled} leased-with={leased_with} task-marker={evidenced} "
        f"diff-staged={staged_diff}",
        file=sys.stderr,
    )
    # The scenario is asserted, not assumed: each fixture holds the road it says it does.
    read_first = asked_reviewer and raw.index('"knowledge_reviewer_of"') < raw.index(
        '"lease_knowledge_review_probes"' if calibration else '"lease_knowledge_reviews"',
    )
    if jobs != 2 or not (marked and controlled and evidenced) or not read_first or (
        leased_with != [[1, leased_with[0][1], 5]]
    ):
        raise SystemExit(
            f"the {scenario} fixture must read the project before its lease, hand the lease the "
            f"budget of 5 and hold two jobs with every marker, got jobs={jobs} "
            f"markers={(marked, controlled, evidenced)} read-first={read_first} "
            f"leased-with={leased_with}"
        )
    if scenario == "tasks" and (
        not staged_diff
        or raw.index('"stage_knowledge_review_evidence"') > raw.index('"stage_knowledge_review_bodies"')
    ):
        raise SystemExit(
            f"the tasks fixture must stage the diff before the bodies, got diff-staged={staged_diff}"
        )
    if calibration and (not probed or blind != 2 or staged_diff):
        raise SystemExit(
            f"the calibration fixture must lease and record probes, mint two blind tokens and stage "
            f"no diff for its pair task, got probes={probed} blind={blind} diff-staged={staged_diff}"
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))
    print(f"wrote {out}", file=sys.stderr)


def _scan_workers(client: Any, scan_fake: Callable[..., object]) -> list[Worker]:  # noqa: ANN401
    """The scan queues an analyze scenario dispatches to: the flavor queues, then the routed ones."""
    return [
        Worker(client, task_queue=SCAN_CLI_QUEUE, activities=[scan_fake, _describe_scan_worker_fake("cli")]),
        # The C# queue: its broken build is what degrades onto the cli worker
        # above, which succeeds — pinning scan(dotnet) → scan(cli) → pull.
        Worker(client, task_queue=SCAN_DOTNET_QUEUE, activities=[
            fake_run_sonarqube_scan_build_fails, _describe_scan_worker_fake("dotnet")]),
        *replay_routed_scan.workers(client),
    ]


async def _generate(scenario: str, out: Path) -> None:
    if scenario.startswith("analysis-queue"):
        await _generate_analysis_queue(out, coalesce=scenario.endswith("-coalesce"))
        return
    global _ACTIVE_SELECTIONS  # noqa: PLW0603 — the fake reads it; scenario picks it
    inp = _build_input(scenario)
    orchestrator_activities = list(_ORCHESTRATOR_FAKES)
    if scenario.startswith("multirepo-full"):
        orchestrator_activities += replay_described_commit.prepare_fakes(scenario, _prepare_root_fake)
    scan_fails = scenario == "legacy-scan-failure"
    build_fails = scenario == "csharp-build-failure"
    _ACTIVE_SELECTIONS = replay_routed_scan.selections(scenario, _CSHARP_SELECTIONS if build_fails else _SELECTIONS)
    scan_fake = fake_run_sonarqube_scan_fails if scan_fails else fake_run_sonarqube_scan
    # A failed scan is best-effort: the pull still runs and the workflow finishes,
    # carrying one error per failed step → ``completed_with_errors``. A failed C#
    # BUILD also degrades to the cli queue first (an extra command) — same status.
    expected_status = replay_routed_scan.status(scenario, degraded=scan_fails or build_fails)

    async def _serve(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        workers = [
            Worker(
                env.client, task_queue=QUEUE,
                workflows=[AnalyzeProjectWorkflow],
                activities=orchestrator_activities,
            ),
            Worker(
                env.client, task_queue=ANALYSIS_QUEUE,
                activities=_ANALYSIS_FAKES,
            ),
            *_scan_workers(env.client, scan_fake),
        ]
        tasks = [asyncio.create_task(_serve(w)) for w in workers]
        try:
            workflow_id = f"replay-fixture-{scenario}"
            handle = await env.client.start_workflow(
                AnalyzeProjectWorkflow.run, inp,
                id=workflow_id, task_queue=QUEUE,
            )
            result = await handle.result()
            print(f"workflow finished: status={result.status}", file=sys.stderr)
            if result.status != expected_status:
                raise SystemExit(
                    f"fixture run must finish as {expected_status}, got "
                    f"{result.status}: {result.errors}"
                )
            if scan_fails and not result.errors:
                raise SystemExit(
                    "scan-failure fixture recorded no errors — the "
                    "error-collection path did not run"
                )
            history = await handle.fetch_history()
            _assert_external_phase_recorded(history)
            replay_routed_scan.check(scenario, _scheduled_activity_types(history))
            if scenario.startswith("multirepo-full"):
                _assert_inline_sweep(history, retired=scenario != "multirepo-full")
            if scenario == "multirepo-full-v3":
                _assert_linking_reported(history)
            replay_described_commit.check(scenario, history, _history_carries_marker, _history_mentions)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))
    print(f"wrote {out}", file=sys.stderr)


# ---------------------------------------------------------------------------
# ReviewGroupsWorkflow scenarios (imported lazily, like the sweeps above: the
# workflow module pulls in shared contracts the analyze fakes do not need).
# ---------------------------------------------------------------------------


def _review_group_fakes() -> list[Any]:
    """Fake activities for a review run — the SIGHTED set, registered for both.

    Registered by NAME, and the same list serves the blind scenario too. Temporal
    ignores a registered activity nobody calls, and the blind run calls none of
    the equipping three: that is precisely the property the blind fixture pins.

    Every parameter carries its REAL type, and that is the opposite of the rule
    the analyze fakes follow — worth stating, because taking the wrong half of it
    costs a silently wrong fixture. Activity ARGUMENTS are decoded against the
    ACTIVITY's own hints, on the worker side; only RESULTS are decoded against
    the workflow's. So ``object`` on a parameter fails every dispatch with
    "Failed decoding arguments" — measured here — and the run still COMPLETES,
    as refusals, leaving a history whose equipping and dispatch commands are
    simply absent. That is why the caller asserts both groups were reviewed
    rather than merely that the workflow returned.

    The analyze fakes' ``object`` annotations are therefore about RETURN types
    that are imported lazily: ``@activity.defn`` evaluates annotations against
    THIS module's globals at decoration time, so a lazily-imported name there
    fails before any history exists. Both parameter types used here
    (``str`` and ``ReviewGroupInput``) are resolvable at module scope, so neither
    problem applies.
    """
    @activity.defn(name="resolve_review_identity")
    async def _identity(project_id: str, repo_id: str) -> dict[str, str]:
        del project_id, repo_id
        return {
            "remote": "https://forge/api", "remote_reason": "",
            "owner_id": "owner-1", "owner_role": "admin",
            "company_id": "co-1", "unknown_reason": "",
        }

    @activity.defn(name="resolve_review_bases")
    async def _bases(
        project_id: str, repo_id: str, remote: str, wanted: list[str],
        owner_id: str = "", provider: str = "", provider_repo_id: str = "",
    ) -> dict[str, Any]:
        # The forge identity arrived as three trailing arguments after these fixtures were
        # first recorded; without them every sighted run refused at this step and the
        # generator could no longer produce the path it exists for.
        del project_id, repo_id, remote, wanted, owner_id, provider, provider_repo_id
        return {
            "clone_path": "/clones/p/r",
            "unreadable_reason": "", "unresolved_reason": "",
        }

    @activity.defn(name="stand_up_review_checkout")
    async def _checkout(
        project_id: str, repo_id: str, sha: str, name: str, hold_seconds: float,
    ) -> dict[str, str]:
        # The reviewer's tree (2026-09-22). Registered for every scenario: a history
        # recorded before it never schedules it, which is the point of those.
        del project_id, repo_id, sha, name, hold_seconds
        return {"reason": ""}

    @activity.defn(name="mint_ingest_token")
    async def _mint(
        owner_id: str, owner_role: str, company_id: str, ttl_seconds: int = 0,
    ) -> str:
        # The optional lifetime: a legacy run mints once with three arguments, a
        # per-dispatch run mints before every wave with four.
        del owner_id, owner_role, company_id, ttl_seconds
        return "token-1"

    @activity.defn(name="stage_review_rules")
    async def _stage(project_id: str, names: list[str]) -> dict[str, Any]:
        # The bodies of the rules the groups name (ADR-169). Registered for every scenario: a
        # history recorded before rules travelled by name never schedules it.
        del project_id
        return {"staged": len(names), "kept": 0, "missing": []}

    @activity.defn(name="run_review_group")
    async def _group(group: ReviewGroupInput) -> str:
        del group
        return json.dumps({"findings": []})

    return [_identity, _bases, _checkout, _mint, _stage, _group]


async def _generate_review_groups(
    out: Path, *, sighted: bool, waves: int = 1, per_dispatch: bool | None = None,
    checkout: bool = False, rules_by_name: bool = False,
) -> None:
    """Drive one review over two groups, blind or sighted.

    ``waves=2`` drives one group more than a wave holds, so the run dispatches in TWO
    waves: the smallest history in which "one reviewer token for the whole run" and "a
    token before every wave" (2026-09-17) are different command sequences. With one wave
    the two record the same commands and differ only in arguments, so the one-wave
    fixtures cannot guard that change. ``per_dispatch`` states which of the two the code
    must produce, and the generator refuses to write a history that says otherwise.

    TWO fixtures, and the blind one is the load-bearing half. The sighted branch
    is gated on an immutable INPUT field (``address.wants_a_checkout``), and every
    history ever recorded before 2026-09-08 decodes an empty address because no
    caller set one — so ``review_groups_blind.json`` is the shape of the entire
    installed base, and it is what goes red if a later edit moves the equipping
    activities out from behind that gate. ``review_groups_sighted.json`` pins the
    new path's command sequence going forward, which nothing else does: the first
    sighted run in production would otherwise be that branch's first check.

    Two groups rather than one, deliberately: a wave is a ``gather``, and a
    fixture with a single group cannot tell concurrent dispatch from sequential.

    ``checkout=True`` is the sighted run as the code writes it since 2026-09-22: one
    ``stand_up_review_checkout`` after the material and before the mint, behind
    ``workflow.patched("review-groups-reviewer-checkout")``. The generator refuses to
    write it without exactly that command and that marker — a checkout fixture that
    recorded neither would guard nothing while looking like it does.

    ``rules_by_name=True`` is a dispatch as review-service composes it since ADR-169: the groups
    NAME their rules, the input carries ``rules_project_id`` and the run's ``checkout_name``,
    and the workflow stages the named bodies before anything else. The staging is gated on the
    input field, so every history above — none of which carries it — replays without it; the
    generator refuses a history in which the staging is not the one and only first command.
    """
    from ai_council_shared.agent_budgets import REVIEW_CALLS_IN_FLIGHT
    from ai_council_shared.agent_job_contract import (
        AGENT_JOB_QUEUE,
        ReviewGroupInput,
    )
    from ai_council_shared.workflows.review_groups import (
        ReviewGroupsInput,
        ReviewMaterialAddress,
    )
    from orchestrator_service.workflows.review_groups import ReviewGroupsWorkflow

    async def _serve(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    address = ReviewMaterialAddress(
        project_id="11111111-1111-1111-1111-111111111111",
        repo_id="22222222-2222-2222-2222-222222222222",
        base_sha="base-sha", head_sha="head-sha",
    ) if sighted else ReviewMaterialAddress()
    if rules_by_name:
        group_inputs = [
            ReviewGroupInput(anchor="services/api", units=[], rule_refs=["a" * 32 + ".md"]),
            ReviewGroupInput(
                anchor="ui/src", units=[], rule_refs=["a" * 32 + ".md", "b" * 32 + ".md"],
            ),
        ]
    elif waves == 1:
        group_inputs = [
            ReviewGroupInput(anchor="services/api", units=[], rules=[]),
            ReviewGroupInput(anchor="ui/src", units=[], rules=[]),
        ]
    else:
        wave = REVIEW_CALLS_IN_FLIGHT
        group_inputs = [
            ReviewGroupInput(anchor=f"pkg/dir{i:02d}", units=[], rules=[])
            for i in range(wave * (waves - 1) + 1)
        ]
    inp = ReviewGroupsInput(
        groups=group_inputs, address=address,
        rules_project_id=address.project_id if rules_by_name else "",
        checkout_name="review-run-fixture" if rules_by_name else "",
    )

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE,
            workflows=[ReviewGroupsWorkflow],
            activities=_review_group_fakes(),
        )
        # The groups are dispatched to the HOST queue, so a second worker must
        # serve it — otherwise the pickup bound fires and the fixture records a
        # timeout instead of the path.
        host_worker = Worker(
            env.client, task_queue=AGENT_JOB_QUEUE,
            activities=_review_group_fakes(),
        )
        tasks = [
            asyncio.create_task(_serve(worker)),
            asyncio.create_task(_serve(host_worker)),
        ]
        try:
            handle = await env.client.start_workflow(
                ReviewGroupsWorkflow.run, inp,
                id=(
                    f"replay-fixture-review-groups{'-sighted' if sighted else '-blind'}"
                    + (f"-{waves}-waves" if waves > 1 else "")
                    + ("-checkout" if checkout else "")
                    + ("-rules-by-name" if rules_by_name else "")
                ),
                task_queue=QUEUE,
            )
            outcomes = await handle.result()
            reviewed = [o for o in outcomes if o.reviewed]
            print(
                f"workflow finished: {len(reviewed)}/{len(outcomes)} groups reviewed",
                file=sys.stderr,
            )
            # A fixture that recorded a REFUSAL would pin the wrong sequence: the
            # refusal returns before the wave, so no group activity is scheduled
            # and the dispatch half would be unguarded while looking covered.
            if len(reviewed) != len(group_inputs):
                reasons = [o.reason for o in outcomes if o.reason]
                raise SystemExit(
                    f"fixture run must review all {len(group_inputs)} groups, got "
                    f"{len(reviewed)}: {reasons}"
                )
            history = await handle.fetch_history()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    if checkout:
        scheduled = _scheduled_activity_types(history)
        trees = scheduled.count("stand_up_review_checkout")
        marked = _history_carries_marker(history, _REVIEWER_CHECKOUT_PATCH)
        print(f"checkouts={trees} marker={marked}", file=sys.stderr)
        if trees != 1 or not marked:
            raise SystemExit(
                f"this code does not produce the reviewer-checkout history: {trees} "
                f"checkout(s), patch marker {'present' if marked else 'absent'}",
            )
        if scheduled.index("stand_up_review_checkout") < scheduled.index(
            "resolve_review_bases",
        ):
            raise SystemExit("the checkout was scheduled before the material it reads")

    if rules_by_name:
        scheduled = _scheduled_activity_types(history)
        staged = scheduled.count("stage_review_rules")
        print(f"stagings={staged} first={scheduled[:1]}", file=sys.stderr)
        if staged != 1 or scheduled[0] != "stage_review_rules":
            raise SystemExit(
                f"this code does not stage the named rules first and once: {scheduled}",
            )

    if per_dispatch is not None:
        mints = _scheduled_activity_types(history).count("mint_ingest_token")
        marked = _history_carries_marker(history, _JOB_TOKEN_PATCH)
        wanted = waves if per_dispatch else 1
        print(f"mints={mints} waves={waves} marker={marked}", file=sys.stderr)
        if mints != wanted or marked != per_dispatch:
            raise SystemExit(
                f"this code does not produce the "
                f"{'per-dispatch' if per_dispatch else 'legacy'} history: {mints} "
                f"mint(s) over {waves} waves, patch marker "
                f"{'present' if marked else 'absent'}",
            )

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))


# ---------------------------------------------------------------------------
# ResolveReviewBasesWorkflow scenarios (the pre-commit review's base check).
# ---------------------------------------------------------------------------

#: The patch that makes the base check address the repository Council KNOWS rather than
#: the remote the caller sent (2026-09-22). Named here rather than imported, like the
#: patches above: the legacy fixture is generated from code that does not carry it.
_BASES_FROM_IDENTITY_PATCH = "review-bases-address-from-identity"

#: What the caller of the live failure sent, 2026-09-22 08:47 UTC: a repository NAME where
#: an id was expected, and its own checkout's forge remote.
_BASES_CALLER_REPO = "northwind-dwh"
_BASES_CALLER_REMOTE = "https://gl.example/dwh/northwind/airflow.git"


def _resolve_review_bases_fakes(*, repository_known: bool) -> list[Any]:
    """The two activities the base check runs, answering as the live install did.

    ``repository_known=False`` is the shape measured on 2026-09-22: the identity read
    finds no repository under the id the caller sent and answers an EMPTY remote with
    its reason. The code of that day fetched the CALLER's remote anyway — anonymously,
    so the private forge answered `could not read Username`, the activity raised the
    finished refusal, and the workflow FAILED. The fake below reproduces that raise, so
    the legacy history carries the failed activity and the failed execution it caused.
    """
    @activity.defn(name="resolve_review_identity")
    async def _identity(project_id: str, repo_id: str) -> dict[str, str]:
        del project_id
        known = {
            "remote": "/projects/local-repo", "remote_reason": "",
            "remote_next_step": "", "provider": "local", "provider_repo_id": "",
        }
        # The answer `review_identity._remote_for` gives since 2026-09-22 — the fact,
        # the repositories that DO exist, and the repair for this absence. The code of
        # the legacy history ignored the extra key, so one fake serves every generation.
        missing = {
            "remote": "",
            "remote_reason": (
                f"this project has no repository with id {repo_id} "
                f"(its repositories: local-repo (r-local))"
            ),
            "remote_next_step": "address one of the repositories listed",
            "provider": "", "provider_repo_id": "",
        }
        return {
            **(known if repository_known else missing),
            "owner_id": "owner-1", "owner_role": "admin",
            "company_id": "co-1", "unknown_reason": "",
        }

    @activity.defn(name="resolve_review_bases")
    async def _bases(
        project_id: str, repo_id: str, remote: str, wanted: list[str],
        owner_id: str = "", provider: str = "", provider_repo_id: str = "",
    ) -> dict[str, Any]:
        del project_id, repo_id, owner_id, provider, provider_repo_id
        if remote.startswith("https://"):
            raise ApplicationError(
                f"Council could not build the review checkout: could not fetch "
                f"{remote}: fatal: could not read Username",
            )
        return {
            "resolvable": list(wanted), "unresolved_reason": "",
            "unreadable_reason": "", "credential_reason": "", "deepened": False,
        }

    return [_identity, _bases]


async def _generate_resolve_review_bases(
    out: Path, *, repository_known: bool, marked: bool,
) -> None:
    """Drive one base check and export its history, refusing a history of the wrong shape.

    Three fixtures, and the legacy one is the load-bearing half. It is recorded from the
    code BEFORE the check addressed the repository Council knows: the identity answers
    "no such repository", the fetch goes to the caller's remote anyway and fails, and the
    history holds a SCHEDULED fetch that the new code would never schedule on this input.
    Only that history goes red if the new branch escapes its ``workflow.patched`` guard.

    ``marked`` states which code the caller believes it is running; the generator checks
    the history against it rather than trusting the flag, so a fixture labelled legacy
    cannot be written from a tree that already carries the patch.
    """
    from orchestrator_service.workflows.resolve_review_bases import (
        ResolveReviewBasesInput,
        ResolveReviewBasesWorkflow,
    )
    from temporalio.client import WorkflowFailureError

    async def _serve(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    inp = ResolveReviewBasesInput(
        project_id="11111111-1111-1111-1111-111111111111",
        repo_id=(
            "22222222-2222-2222-2222-222222222222" if repository_known
            else _BASES_CALLER_REPO
        ),
        remote=_BASES_CALLER_REMOTE,
        wanted=["14cf21f660a56dba854275978478ae2489cb9a97"],
        resolve_identity=True,
    )
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE,
            workflows=[ResolveReviewBasesWorkflow],
            activities=_resolve_review_bases_fakes(repository_known=repository_known),
        )
        task = asyncio.create_task(_serve(worker))
        try:
            handle = await env.client.start_workflow(
                ResolveReviewBasesWorkflow.run, inp,
                id=(
                    "replay-fixture-resolve-review-bases"
                    + ("-known" if repository_known else "-unknown")
                    + ("-marked" if marked else "-legacy")
                ),
                task_queue=QUEUE,
            )
            try:
                outcome: Any = await handle.result()
            except WorkflowFailureError as exc:
                outcome = f"FAILED: {exc.cause}"
            print(f"workflow finished: {outcome}", file=sys.stderr)
            history = await handle.fetch_history()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    carries = _history_carries_marker(history, _BASES_FROM_IDENTITY_PATCH)
    fetched = "resolve_review_bases" in _scheduled_activity_types(history)
    print(f"marker={carries} fetch_scheduled={fetched}", file=sys.stderr)
    if carries != marked:
        raise SystemExit(
            f"this code does not produce the {'patched' if marked else 'legacy'} "
            f"history: the patch marker is {'present' if carries else 'absent'}",
        )
    # On the patched code an unknown repository is refused BEFORE any fetch; on the legacy
    # code it is fetched anyway. A fixture recording the other shape pins nothing.
    if fetched != (repository_known or not marked):
        raise SystemExit(
            f"unexpected fetch shape for repository_known={repository_known} "
            f"marked={marked}: fetch {'scheduled' if fetched else 'absent'}",
        )

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))


# ---------------------------------------------------------------------------
# SyncBranchesWorkflow scenarios (imported lazily, like the sweeps above).
# ---------------------------------------------------------------------------

#: The patch retiring the analysis's own branch writer (ADR-107). Named here rather than
#: imported: this script runs against a worktree of another release when a historical
#: fixture is generated, and that tree may not carry the constant.
_INLINE_SWEEP_RETIRED_PATCH = "branch-sync-inline-retired"

#: The one project a branch-sweep fixture sweeps.
_SWEEP_PROJECT = "11111111-1111-1111-1111-111111111111"


def _sync_branches_fakes(
    *,
    sweep_fails: bool,
    plan_fails: bool = False,
    with_stale: bool = False,
    refresh_unread: bool = False,
) -> list[Any]:
    """Fake activities for one branch sweep of a one-repository project.

    Parameters are ``Any`` rather than their real types, and that is safe HERE: these
    fakes read none of them, and ``Any`` hands a payload over as plain JSON — unlike
    ``object``, which refuses to decode it (see ``_review_group_fakes``). The result
    types are imported lazily, for the reason the analyze fakes give.

    ``plan_fails`` lets the sweep SUCCEED with one stale overlay and fails the plan for
    it — the step after the sweep, which ended the whole pass until a failed plan was
    recorded instead (2026-09-16).

    ``refresh_unread`` makes the v2 refresh report one repository it could not read
    (defect E, 2026-09-23) — the pass must carry it to its row and still finish.
    """
    from orchestrator_service.activities.sync_branches import (
        BranchSyncResult,
        ReposToSync,
        RepoToSync,
        StaleOverlaySpec,
    )

    @activity.defn(name="resolve_repos_to_sync")
    async def _resolve(project_id: str, requester_user_id: str) -> Any:  # noqa: ANN401
        del project_id, requester_user_id
        return ReposToSync(
            repos=[RepoToSync(name="api", repo_id="22222222-2222-2222-2222-222222222222")],
            owner_user_id="owner-1",
        )

    @activity.defn(name="refresh_branch_refs")
    async def _refresh(project_id: str, user_id: str) -> int:
        del project_id, user_id
        return 1

    @activity.defn(name="refresh_branch_refs_v2")
    async def _refresh_v2(project_id: str, user_id: str) -> Any:  # noqa: ANN401
        """The refresh that names what it could not read. The RESULT type is the real one:
        a workflow that cannot decode an activity's result retries its task for ever."""
        del project_id, user_id
        from orchestrator_service.activities.sync_branches import BranchRefsRefresh

        return BranchRefsRefresh(
            refreshed=0 if refresh_unread else 1,
            unread=[
                "Reading the branches of api from its forge failed: git ls-remote failed: "
                "fatal: unable to access the forge — this pass swept its branches as Council "
                "last read them",
            ] if refresh_unread else [],
        )

    @activity.defn(name="sync_project_branches")
    async def _sweep(
        project_id: str,
        repos: Any,  # noqa: ANN401
        known_parents: Any,  # noqa: ANN401
        owner_user_id: str,
    ) -> Any:  # noqa: ANN401
        del project_id, known_parents, owner_user_id
        if sweep_fails:
            # What a sweep that outgrew its budget looks like from the workflow: the
            # activity failed, and no retry follows (`maximum_attempts=1`).
            raise ApplicationError(
                "the sweep did not finish inside its budget", non_retryable=True,
            )
        return BranchSyncResult(
            repos_synced=len(repos), branches_upserted=3, edges_written=2,
            stale_overlays=[
                StaleOverlaySpec(
                    repo_id="22222222-2222-2222-2222-222222222222",
                    branch="feat/x",
                    reason="tip_moved",
                ),
            ] if (plan_fails or with_stale) else [],
        )

    @activity.defn(name="plan_overlay_recompute")
    async def _plan(project_id: str, repos: Any, stale: Any) -> Any:  # noqa: ANN401
        del project_id, repos, stale
        raise ApplicationError("git diff exited 128 while planning", non_retryable=True)

    @activity.defn(name="plan_overlay_recompute_v2")
    async def _plan_v2(project_id: str, repos: Any, stale: Any) -> Any:  # noqa: ANN401
        """The post-ADR-107 planner: declines the one stale overlay and says why.

        The RESULT type is the real one, and that half is not optional — a workflow that
        cannot decode an activity's result does not fail, it retries its task for ever.

        The ARGUMENTS stay `Any`, and the skip names the branch `_sweep` emits rather than
        reading it back. Two reasons, one of them measured here: annotating `stale` with its
        real type does not work in this file, because the type is imported inside this
        function while Temporal resolves the annotation against the MODULE's globals —
        `NameError: name 'StaleOverlaySpec' is not defined`. And `Any` hands the payload over
        as plain JSON, so reading `.repo_id` off it dies with `'dict' object has no
        attribute`. A fake that does not read its input avoids both.
        """
        del project_id, repos, stale
        from orchestrator_service.activities.sync_branches import (
            OverlayPlanning,
            OverlaySkip,
        )

        if plan_fails:
            raise ApplicationError("git diff exited 128 while planning", non_retryable=True)
        return OverlayPlanning(skipped=[
            OverlaySkip(
                repo_id="22222222-2222-2222-2222-222222222222",
                branch="feat/x",
                reason="it IS the base branch",
            ),
        ])

    @activity.defn(name="record_branch_sync_run")
    async def _record(report: Any) -> bool:  # noqa: ANN401
        del report
        return True

    return [_resolve, _refresh, _refresh_v2, _sweep, _plan, _plan_v2, _record]


async def _generate_sync_branches(
    out: Path,
    *,
    sweep_fails: bool,
    plan_fails: bool = False,
    skips: bool = False,
    refresh_unread: bool = False,
) -> None:
    """Drive one branch sweep, passing or failing — at the sweep, or at the plan after it.

    The FAILING ones are load-bearing: each is the shape of every history such a pass
    recorded before a failed pass learned to journal itself (2026-09-16), so each has to
    be generated from the code BEFORE that change, and each journal command has to stay
    behind ``workflow.patched`` for it to keep replaying. There are two because the patch
    is read in two places, and one history can only take one of them. The passing one
    pins the ordinary sequence, which had no fixture at all.
    """
    from orchestrator_service.workflow_ids import branch_sync_workflow_id
    from orchestrator_service.workflows.sync_branches import (
        SyncBranchesInput,
        SyncBranchesWorkflow,
    )
    from temporalio.client import WorkflowFailureError

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE,
            workflows=[SyncBranchesWorkflow],
            activities=_sync_branches_fakes(
                sweep_fails=sweep_fails, plan_fails=plan_fails, with_stale=skips,
                refresh_unread=refresh_unread,
            ),
        )
        meant_to_fail = sweep_fails or plan_fails
        async with worker:
            handle = await env.client.start_workflow(
                SyncBranchesWorkflow.run,
                SyncBranchesInput(project_id=_SWEEP_PROJECT, user_id="owner-1"),
                id=branch_sync_workflow_id(_SWEEP_PROJECT),
                task_queue=QUEUE,
            )
            try:
                await handle.result()
                failed = False
            except WorkflowFailureError:
                failed = True
            # A fixture that recorded the other outcome would pin the wrong sequence.
            if failed != meant_to_fail:
                raise SystemExit(
                    f"fixture run was meant to {'fail' if meant_to_fail else 'pass'} "
                    "and did not",
                )
            history = await handle.fetch_history()

    # The control. The skips road swaps one activity type for another, so a fixture that
    # recorded the OLD planner would pin the sequence this change exists to move — and would
    # do it silently, since both roads finish the pass.
    planned_v2 = any(
        e.get("activityTaskScheduledEventAttributes", {})
        .get("activityType", {}).get("name") == "plan_overlay_recompute_v2"
        for e in history.to_json_dict().get("events", [])
    )
    print(f"planner_v2_scheduled={planned_v2}", file=sys.stderr)
    if skips and not planned_v2:
        raise SystemExit(
            "the pass did not reach the v2 planner — this history cannot pin ADR-107's "
            "overlay-skips road",
        )
    # The same control for the refresh that names what it could not read (defect E): a history
    # that scheduled the OLD refresh would pin the sequence the patch exists to move.
    refreshed_v2 = any(
        e.get("activityTaskScheduledEventAttributes", {})
        .get("activityType", {}).get("name") == "refresh_branch_refs_v2"
        for e in history.to_json_dict().get("events", [])
    )
    print(f"refresh_v2_scheduled={refreshed_v2}", file=sys.stderr)
    if refresh_unread and not refreshed_v2:
        raise SystemExit(
            "the pass did not reach the v2 refresh — this history cannot pin the road that "
            "names an unread forge",
        )

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))


# ---------------------------------------------------------------------------
# MrReviewSweepWorkflow scenarios (imported lazily, like the sweeps above).
# ---------------------------------------------------------------------------

#: The patch that makes each project's pass leave its status behind (ADR-147). Spelled here
#: rather than imported: the LEGACY fixture is generated from code that predates the constant.
_MR_SWEEP_RECORDS_PATCH = "mr-sweep-records-status"
#: The patch that makes a tick serve the review requests people left (ADR-184) — spelled here
#: for the same reason.
_MR_SWEEP_SERVES_PATCH = "mr-sweep-serves-review-requests"

#: Two watched projects. The first reaches every per-merge-request outcome the sweep has, and
#: carries a local and an unreadable repository beside its forge one; the second's pass fails
#: at its first step. One tick therefore holds every road a record can be written from.
_MR_SWEEP_PROJECT = "11111111-1111-1111-1111-111111111111"
_MR_SWEEP_FAILING_PROJECT = "33333333-3333-3333-3333-333333333333"
_MR_SWEEP_FORGE_REPO = "22222222-2222-2222-2222-222222222222"
_MR_SWEEP_LOCAL_REPO = "44444444-4444-4444-4444-444444444444"
_MR_SWEEP_UNREADABLE_REPO = "55555555-5555-5555-5555-555555555555"
_MR_SWEEP_FAILING_REPO = "66666666-6666-6666-6666-666666666666"
_MR_SWEEP_WATCHED_SINCE = 1_000


def _mr_review_sweep_fakes(*, requests: bool = False) -> list[Any]:
    """Fake activities for one MR-sweep tick, registered by NAME.

    Results are the real dataclasses — the workflow decodes them against the real
    activities' annotations — imported lazily for the reason the analyze fakes give. The
    annotations here stay ``Any``: a type imported inside this function cannot be resolved
    against the module's globals (see ``_plan_v2``), and ``Any`` hands arguments over as
    plain JSON, which these fakes only route on.

    ``requests`` puts one open review request per road a request can take (ADR-184) on the
    page; without it nobody left one. The two request fakes are registered either way — code
    older than them never schedules them, and newer code must not end its tick on an
    unregistered activity. Their dataclasses are built inside the fakes, so a LEGACY scenario
    run on code that predates them imports nothing it lacks.
    """
    from orchestrator_service.activities.mr_review_sweep import (
        DispatchResult,
        MrWatermark,
        OpenMr,
        OpenMrsResult,
        RepoToSweep,
        WatchedProjectToSweep,
    )

    @activity.defn(name="list_projects_for_mr_watch")
    async def _projects() -> Any:  # noqa: ANN401
        return [
            WatchedProjectToSweep(
                project_id=_MR_SWEEP_PROJECT, name="watched", owner_id="owner-1",
                mr_watch_enabled_at=_MR_SWEEP_WATCHED_SINCE,
                repositories=[
                    RepoToSweep(
                        repo_id=_MR_SWEEP_FORGE_REPO, provider="gitlab", provider_repo_id="7",
                    ),
                    RepoToSweep(repo_id=_MR_SWEEP_LOCAL_REPO, provider="local"),
                    RepoToSweep(
                        repo_id=_MR_SWEEP_UNREADABLE_REPO, provider="gitlab",
                        provider_repo_id="8",
                    ),
                ],
            ),
            WatchedProjectToSweep(
                project_id=_MR_SWEEP_FAILING_PROJECT, name="failing", owner_id="owner-2",
                mr_watch_enabled_at=_MR_SWEEP_WATCHED_SINCE,
                repositories=[
                    RepoToSweep(
                        repo_id=_MR_SWEEP_FAILING_REPO, provider="gitlab",
                        provider_repo_id="9",
                    ),
                ],
            ),
        ]

    @activity.defn(name="list_mr_review_watermarks")
    async def _watermarks(project_id: str) -> Any:  # noqa: ANN401
        if project_id == _MR_SWEEP_FAILING_PROJECT:
            # What a pass that could not start looks like from the workflow: the activity
            # failed and no retry follows.
            raise ApplicationError(
                "state-service refused to read the watermarks", non_retryable=True,
            )
        return [
            MrWatermark(
                repo_id=_MR_SWEEP_FORGE_REPO, provider_mr_id="mr-3",
                reviewed_head_sha="sha-3",
            ),
        ]

    @activity.defn(name="list_open_mrs_for_repo")
    async def _open_mrs(owner_id: str, repo: Any) -> Any:  # noqa: ANN401
        del owner_id
        repo_id = repo["repo_id"]
        if repo_id == _MR_SWEEP_UNREADABLE_REPO:
            return OpenMrsResult(
                repo_id=repo_id,
                error="the forge answered 401: the owner's token was revoked",
            )

        def mr(number: int, *, head: str, branch: str, created: int = 2_000) -> Any:  # noqa: ANN401
            return OpenMr(
                provider_mr_id=f"mr-{number}", number=number, source_branch=branch,
                head_sha=head, created_at=created,
                web_url=f"https://forge.example/group/app/-/merge_requests/{number}",
            )

        return OpenMrsResult(repo_id=repo_id, mrs=[
            mr(1, head="sha-1", branch="feat/old", created=500),  # before watching began
            mr(2, head="", branch="feat/headless"),               # the forge named no head
            mr(3, head="sha-3", branch="feat/reviewed"),          # already at the reviewed head
            mr(4, head="sha-4", branch="feat/ok"),                # dispatched, then stamped
            mr(5, head="sha-5", branch="feat/refused"),           # the doer refused
            mr(6, head="sha-6", branch="feat/new"),               # waiting for its analysis
            mr(7, head="sha-7", branch="feat/broken"),            # the dispatch call broke
        ])

    @activity.defn(name="dispatch_mr_review")
    async def _dispatch(
        project_id: str, repo_id: str, branch: str, head_sha: str = "",
    ) -> Any:  # noqa: ANN401
        del project_id, repo_id, head_sha
        if branch == "feat/refused":
            return DispatchResult(refused="review is not wired on this deployment")
        if branch == "feat/new":
            return DispatchResult(
                refused="nobody has analysed this branch yet; its analysis was ordered",
                awaiting_analysis=True,
            )
        if branch == "feat/broken":
            return DispatchResult(error="review-service is unreachable")
        # The review requests' lines (ADR-184). Only the request road asks for them, and only
        # code whose DispatchResult carries `not_started` takes that road, so a LEGACY scenario
        # run on older code never evaluates these calls.
        if branch == "pull/11":
            return DispatchResult(
                refused="its analysis has been ordered", awaiting_analysis=True,
                not_started="LINE_NOT_ANALYSED",
            )
        if branch == "main":
            return DispatchResult(
                refused="this line is the base of its repository", not_started="LINE_IS_BASE",
            )
        if branch == "pull/14":
            return DispatchResult(error="review-service is unreachable")
        return DispatchResult(run_id="run-4")

    @activity.defn(name="stamp_mr_review_dispatched")
    async def _stamp(
        project_id: str, repo_id: str, provider_mr_id: str,
        reviewed_head_sha: str, review_run_id: str,
    ) -> bool:
        del project_id, repo_id, provider_mr_id, reviewed_head_sha, review_run_id
        return True

    @activity.defn(name="record_mr_sweep")
    async def _record(record: Any) -> bool:  # noqa: ANN401
        del record
        return True

    @activity.defn(name="list_open_review_requests")
    async def _open_requests(limit: int) -> Any:  # noqa: ANN401
        del limit
        from orchestrator_service.activities.mr_review_sweep import (
            OpenReviewRequestsPage,
            ReviewRequestToServe,
        )

        if not requests:
            return OpenReviewRequestsPage()
        now = int(time.time())

        def asked(branch: str, age: int) -> Any:  # noqa: ANN401
            return ReviewRequestToServe(
                project_id=_MR_SWEEP_PROJECT, repo_id=_MR_SWEEP_FORGE_REPO, branch=branch,
                requested_by="user-1", requested_at=now - age,
            )

        # Oldest first, as state-service lists them; the broken ask stops the pass before
        # the last one, which the tick must count as not reached.
        return OpenReviewRequestsPage(
            requests=[
                asked("pull/13", 2 * 86_400),  # a day passed: expired, not asked
                asked("pull/10", 600),         # a run starts
                asked("pull/11", 500),         # waiting for its analysis
                asked("main", 400),            # the base line: refused
                asked("pull/14", 300),         # review-service not reached: the pass stops
                asked("pull/15", 200),         # not reached
            ],
            open_total=7,                      # one more than the page: deferred
        )

    @activity.defn(name="settle_review_request")
    async def _settle(settlement: Any) -> bool:  # noqa: ANN401
        del settlement
        return True

    return [
        _projects, _watermarks, _open_mrs, _dispatch, _stamp, _record,
        _open_requests, _settle,
    ]


async def _generate_mr_review_sweep(out: Path, *, recorded: bool) -> None:
    """Drive one MR-sweep tick and export its history, refusing one of the wrong shape.

    The LEGACY history is the load-bearing half of the pair: recorded from the code before a
    project's pass left its status behind (ADR-147), it holds no record command and no patch
    marker, and it goes red the moment the record escapes ``workflow.patched``. The tick holds
    both a finished and a failed project because the record is written after either; a history
    with only one of them would leave the other road unguarded.
    """
    from orchestrator_service.workflows.mr_review_sweep import (
        MrReviewSweepInput,
        MrReviewSweepWorkflow,
    )

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE,
            workflows=[MrReviewSweepWorkflow],
            activities=_mr_review_sweep_fakes(),
        )
        async with worker:
            handle = await env.client.start_workflow(
                MrReviewSweepWorkflow.run, MrReviewSweepInput(),
                id="replay-fixture-mr-review-sweep-" + ("recorded" if recorded else "legacy"),
                task_queue=QUEUE,
            )
            output = await handle.result()
            history = await handle.fetch_history()

    carries = _history_carries_marker(history, _MR_SWEEP_RECORDS_PATCH)
    records = _scheduled_activity_types(history).count("record_mr_sweep")
    print(f"marker={carries} records={records} output={output}", file=sys.stderr)
    if carries != recorded:
        raise SystemExit(
            f"this code does not produce the {'recorded' if recorded else 'legacy'} "
            f"history: the patch marker is {'present' if carries else 'absent'}",
        )
    # One record per project — the failed one included — or none at all on the old code.
    if records != (2 if recorded else 0):
        raise SystemExit(f"expected {2 if recorded else 0} record commands, saw {records}")
    # The tick must have taken every road, or the history pins less than its name claims.
    reached = {
        "before watch": output.mrs_before_watch_started,
        "no head": output.mrs_without_a_head,
        "already reviewed": output.mrs_already_at_reviewed_head,
        "dispatched": output.reviews_dispatched,
        "refused": output.dispatch_refused,
        "awaiting analysis": output.mrs_awaiting_analysis,
        "dispatch failed": output.dispatch_failures,
        "no forge": output.repositories_without_a_forge,
        "unreadable": output.repositories_unreadable,
    }
    missed = sorted(name for name, count in reached.items() if count != 1)
    if missed or output.failed_project_ids != [_MR_SWEEP_FAILING_PROJECT]:
        raise SystemExit(
            f"the tick missed roads {missed} or failed {output.failed_project_ids}",
        )

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))


async def _generate_mr_review_sweep_serves(out: Path) -> None:
    """One MR-sweep tick that also serves the review requests people left (ADR-184).

    The tick of the recorded scenario, plus a page of open requests taking every road a
    request can: a run, a refusal waiting repairs, one it does not, a day of waiting, a
    review-service that could not be asked — which stops the pass — and one not reached. The
    two older MR-sweep histories are this patch's legacy half.
    """
    from orchestrator_service.workflows.mr_review_sweep import (
        MrReviewSweepInput,
        MrReviewSweepWorkflow,
    )

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE,
            workflows=[MrReviewSweepWorkflow],
            activities=_mr_review_sweep_fakes(requests=True),
        )
        async with worker:
            handle = await env.client.start_workflow(
                MrReviewSweepWorkflow.run, MrReviewSweepInput(),
                id="replay-fixture-mr-review-sweep-serves-requests",
                task_queue=QUEUE,
            )
            output = await handle.result()
            history = await handle.fetch_history()

    scheduled = _scheduled_activity_types(history)
    print(f"output={output}", file=sys.stderr)
    if not _history_carries_marker(history, _MR_SWEEP_SERVES_PATCH):
        raise SystemExit("this code does not serve review requests: the marker is absent")
    reached = {
        "dispatched": output.requests_dispatched,
        "waiting": output.requests_waiting,
        "refused": output.requests_refused,
        "expired": output.requests_expired,
        "dispatch failed": output.requests_dispatch_failed,
        "not reached": output.requests_not_reached,
        "deferred": output.review_requests_deferred,
    }
    missed = sorted(name for name, count in reached.items() if count != 1)
    # Five settles: every request asked or expired; the one not reached is not written.
    if missed or scheduled.count("settle_review_request") != 5:
        raise SystemExit(
            f"the tick missed request roads {missed} or settled "
            f"{scheduled.count('settle_review_request')} requests",
        )

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))


# ---------------------------------------------------------------------------
# Host-job sweeps that hand a minted token to the host worker (imported lazily).
# ---------------------------------------------------------------------------

#: The patch id a per-dispatch token history carries and a legacy one must not. Spelled
#: here rather than imported, because a LEGACY fixture is generated from code that predates
#: the constant — importing it would make the legacy scenario impossible to run at all.
_JOB_TOKEN_PATCH = "job-token-per-dispatch"
_REVIEWER_CHECKOUT_PATCH = "review-groups-reviewer-checkout"


def _decoded_payloads(node: Any) -> list[bytes]:  # noqa: ANN401
    """Every payload body under ``node``, base64-decoded.

    Temporal writes payload bodies as base64 in the JSON a history exports to, so anything
    that wants to read what a command CARRIED has to decode rather than match text.
    """
    import base64  # noqa: PLC0415

    out: list[bytes] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "payloads" and isinstance(value, list):
                out.extend(
                    base64.b64decode(item["data"])
                    for item in value
                    if isinstance(item, dict) and item.get("data")
                )
            else:
                out.extend(_decoded_payloads(value))
    elif isinstance(node, list):
        for item in node:
            out.extend(_decoded_payloads(item))
    return out


def _assert_inline_sweep(history: Any, *, retired: bool) -> None:  # noqa: ANN401
    """The retirement fixture must PROVE what it is a fixture for (ADR-107).

    Two facts, and one without the other proves nothing. The marker alone would also appear
    on a run that recorded it and scheduled the activity anyway; the absent activity alone is
    what a run that died before step 2.6b shows. Together they say: this code reached the
    step, took the new branch, and wrote no branch graph of its own.

    Checked in BOTH directions, and the other direction is only reachable from a WORKTREE of
    a release that predates the retirement: this tree skips the step unconditionally, so a
    plain `--scenario multirepo-full` here can no longer record an in-flight history and must
    refuse rather than write a file that silently is not one.

        W=<worktree at the deployed release>
        PYTHONPATH="$W/services/orchestrator/src:$W/packages/shared/src" \
            uv run python scripts/gen-replay-history.py --scenario multirepo-full \
            --out .../analyze_multirepo_inline_sweep.json

    The committed `analyze_multirepo_full.json` is NOT that history — it predates step 2.6b
    entirely and carries no markers, which is why the guard needed a fixture recorded on
    purpose rather than the one that happened to be there.
    """
    scheduled = any(
        e.get("activityTaskScheduledEventAttributes", {})
        .get("activityType", {})
        .get("name") == "sync_project_branches"
        for e in history.to_json_dict().get("events", [])
    )
    marked = _history_carries_marker(history, _INLINE_SWEEP_RETIRED_PATCH)
    print(f"inline_sweep_scheduled={scheduled} retirement_marker={marked}", file=sys.stderr)
    if retired and (scheduled or not marked):
        raise SystemExit(
            "this code does not produce the RETIRED history: the inline sweep was "
            f"{'scheduled' if scheduled else 'not scheduled'} and the patch marker is "
            f"{'present' if marked else 'absent'}",
        )
    if not retired and not scheduled:
        raise SystemExit(
            "no inline sweep was scheduled, so this run is NOT an in-flight history: "
            "point PYTHONPATH at a worktree of a release that predates ADR-107, or the "
            "file written here would be a second copy of the retired fixture",
        )


#: Spelled here for the reason ``_JOB_TOKEN_PATCH`` is: a history generated from a worktree that
#: predates the constant must still be writable.
_POST_ANALYSIS_PROGRESS_PATCH = "post-analysis-progress"


def _assert_external_phase_recorded(history: Any) -> None:  # noqa: ANN401
    """Every analyze scenario selects sources that scan, so its history must hold the pull.

    Step 2.8 swallows a failure to resolve the sources and carries on, so a fake whose
    signature drifted from the workflow's call records a run with no external phase at all —
    and that history replays green while pinning nothing of the step it was generated for.
    """
    scheduled = _scheduled_activity_types(history)
    if "run_external_analysis" not in scheduled:
        raise SystemExit(
            "the history holds no external-findings pull, so step 2.8 did not run: a fake on "
            f"its road no longer matches the workflow's call (scheduled: {sorted(set(scheduled))})",
        )


def _assert_linking_reported(history: Any) -> None:  # noqa: ANN401
    """The v3 fixture must PROVE it recorded the ``linking`` report and its marker.

    Either alone proves nothing: a marker without the report is a run that took the new branch
    and wrote nothing, and a report without the marker cannot be told from a history that
    predates the gate.
    """
    marked = _history_carries_marker(history, _POST_ANALYSIS_PROGRESS_PATCH)
    reported = _history_mentions(history, '"linking"')
    print(f"linking_marker={marked} linking_reported={reported}", file=sys.stderr)
    if not (marked and reported):
        raise SystemExit(
            "this code does not produce the post-analysis progress history: marker "
            f"{'present' if marked else 'absent'}, linking report "
            f"{'present' if reported else 'absent'}",
        )


def _history_carries_marker(history: Any, patch_id: str) -> bool:  # noqa: ANN401
    """Whether the recorded history holds ``patch_id``'s marker.

    A patch marker is a ``MARKER_RECORDED`` event named ``core_patch`` whose ``patch-data``
    payload is ``{"id": "<patch id>", "deprecated": false}``.

    The payload is DECODED rather than matched as text. The previous version compared the
    base64 of the quoted id against the base64 of the whole payload, which is a substring only
    when the id's encoding happens to land on a 3-byte boundary — true for
    ``job-token-per-dispatch`` (24 bytes with its quotes) and false for
    ``analysis-queue-coalesce`` (25). It therefore answered "no marker" for a history that
    plainly carried one, and the failure was invisible because the only assertions built on it
    were satisfied by a False.
    """
    for event in history.to_json_dict().get("events", []):
        attrs = event.get("markerRecordedEventAttributes")
        if not attrs:
            continue
        for body in _decoded_payloads(attrs):
            try:
                if json.loads(body).get("id") == patch_id:
                    return True
            except (ValueError, AttributeError):
                continue
    return False


def _history_mentions(history: Any, text: str) -> bool:  # noqa: ANN401
    """Whether ``text`` appears in anything a recorded command carried."""
    needle = text.encode()
    return any(
        needle in body for body in _decoded_payloads(history.to_json_dict())
    )


def _scheduled_activity_types(history: Any) -> list[str]:  # noqa: ANN401
    return [
        event["activityTaskScheduledEventAttributes"]["activityType"]["name"]
        for event in history.to_json_dict().get("events", [])
        if "activityTaskScheduledEventAttributes" in event
    ]


#: The model each distill job carried, as the host fake received it — the history holds it base64.
_DISTILL_MODELS_SEEN: list[str] = []


def _ticket_source_poll_fakes(tickets: int, *, daily_budget: int | None = None) -> list[Any]:
    """Fake activities for one ticket-poll sweep over ONE source with ``tickets`` changes.

    ``tickets`` is chosen by the caller as one more than the batch size, so the sweep
    dispatches TWO distill batches — the smallest history in which "one token for the whole
    source" and "one token per batch" are different command sequences.

    The mint fake takes an optional third argument: the legacy workflow sends two, the
    per-dispatch one also sends the lifetime it derived. Arguments are decoded against THIS
    signature on the worker side, so one fake serves both scenarios.
    """
    from ai_council_shared.agent_job_contract import TicketDistillResult
    from orchestrator_service.activities.ticket_source_poll import (
        TicketDistillItem,
        TicketSourceToPoll,
        TicketSyncResult,
    )

    @activity.defn(name="list_ticket_sources_for_poll")
    async def _list() -> Any:  # noqa: ANN401
        return [TicketSourceToPoll(
            source_id="bind-1", project_id=_SWEEP_PROJECT, owner_id="owner-1",
            provider="redmine", base_url="https://redmine.example",
            project_identifier="proj",
        )]

    @activity.defn(name="list_named_ticket_sources")
    async def _named(project_id: str, source_ids: Any) -> Any:  # noqa: ANN401
        return [
            TicketSourceToPoll(
                source_id=source_id, project_id=project_id, owner_id="owner-1",
                provider="github", base_url="https://api.github.com",
                project_identifier="smoke/tickets",
            )
            for source_id in source_ids
        ]

    @activity.defn(name="sync_ticket_source")
    async def _sync(source: Any) -> Any:  # noqa: ANN401
        del source
        return TicketSyncResult(
            source_id="bind-1", tickets_written=tickets,
            distillable=[
                TicketDistillItem(
                    external_id=str(100 + i), subject=f"Ticket {100 + i}",
                    fingerprint=f"fp-{i}", updated_on_seconds=1_700_000_000 + i,
                    graph_fqn=f"{_SWEEP_PROJECT}::ticket/redmine/{100 + i}",
                )
                for i in range(tickets)
            ],
        )

    @activity.defn(name="mint_ticket_distill_token")
    async def _mint(owner_id: str, project_id: str, ttl_seconds: int = 0) -> str:
        del owner_id, project_id, ttl_seconds
        return "token-1"

    @activity.defn(name="run_ticket_distill")
    async def _distill(job: Any) -> Any:  # noqa: ANN401
        _DISTILL_MODELS_SEEN.append(str(job.get("model", "")))
        return [
            TicketDistillResult(
                external_id=str(ticket["external_id"]), status="distilled",
                entries_written=1,
                knowledge_fqn=f"{_SWEEP_PROJECT}::knowledge/note/{ticket['external_id']}",
            )
            for ticket in job["tickets"]
        ]

    @activity.defn(name="advance_ticket_distill")
    async def _advance(
        source_id: str, external_id: str, fingerprint: str, subject: str,
        updated_on_seconds: int, graph_fqn: str, knowledge_fqn: str, reading_version: int = 0,
    ) -> None:
        del source_id, external_id, fingerprint, subject
        del updated_on_seconds, graph_fqn, knowledge_fqn, reading_version

    @activity.defn(name="record_ticket_distill_run")
    async def _record(
        source_id: str, external_id: str, subject: str, status: str,
        entries_written: int, error: str, corrected: Any = None,  # noqa: ANN401
        attempts: int = 0, refused_tools: Any = None,  # noqa: ANN401
    ) -> None:
        del source_id, external_id, subject, status, entries_written, error
        del corrected, attempts, refused_tools

    @activity.defn(name="set_ticket_source_poll_status")
    async def _status(source_id: str, status: str, error: str) -> None:
        del source_id, status, error

    fakes = [_list, _named, _sync, _mint, _distill, _advance, _record, _status]
    # How the project distills (KC-2.18), read by the sweep itself. The code before it has no such
    # activity and never asks, so the fake exists only where the module does.
    try:
        from orchestrator_service.activities.ticket_distill_controls import TicketDistillControls
    except ImportError:
        return fakes

    @activity.defn(name="ticket_distill_controls")
    async def _controls(project_id: str) -> Any:  # noqa: ANN401
        del project_id
        return TicketDistillControls(model="m-project", daily_budget=daily_budget, spent_today=0)

    return [*fakes, _controls]


async def _generate_ticket_source_poll(out: Path, *, per_dispatch: bool) -> None:
    """Drive one ticket-poll sweep whose source distils in TWO batches.

    ``legacy`` is the shape of every sweep recorded before the job token was minted per
    dispatch (2026-09-17): ONE mint, then both batches — and it has to come from the code
    before that change, because only a history with no patch marker can catch the guard's
    removal. ``per-dispatch`` pins the new sequence, a mint before EACH batch.

    The generator refuses to write either fixture from the wrong code, by reading the
    history it is about to write rather than trusting the scenario's name.
    """
    from orchestrator_service.config import settings
    from orchestrator_service.workflows.ticket_source_poll import (
        AGENT_JOB_QUEUE,
        TicketSourcePollSweepInput,
        TicketSourcePollSweepWorkflow,
    )

    batch = max(1, settings.ticket_distill_batch_size)
    tickets = batch + 1

    async def _serve(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE,
            workflows=[TicketSourcePollSweepWorkflow],
            activities=_ticket_source_poll_fakes(tickets),
        )
        # The distill goes to the HOST queue; without a worker there the pickup bound
        # fires and the fixture records a refusal instead of the path.
        host_worker = Worker(
            env.client, task_queue=AGENT_JOB_QUEUE,
            activities=_ticket_source_poll_fakes(tickets),
        )
        tasks = [
            asyncio.create_task(_serve(worker)),
            asyncio.create_task(_serve(host_worker)),
        ]
        try:
            handle = await env.client.start_workflow(
                TicketSourcePollSweepWorkflow.run, TicketSourcePollSweepInput(),
                id="replay-fixture-ticket-source-poll",
                task_queue=QUEUE,
            )
            result = await handle.result()
            history = await handle.fetch_history()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    scheduled = _scheduled_activity_types(history)
    mints = scheduled.count("mint_ticket_distill_token")
    batches = scheduled.count("run_ticket_distill")
    marked = _history_carries_marker(history, _JOB_TOKEN_PATCH)
    print(
        f"workflow finished: distilled={result.tickets_distilled} batches={batches} "
        f"mints={mints} marker={marked}",
        file=sys.stderr,
    )
    if result.tickets_distilled != tickets or batches != 2:  # noqa: PLR2004 — two batches
        raise SystemExit(
            f"fixture run must distil {tickets} tickets in 2 batches, got "
            f"{result.tickets_distilled} in {batches}",
        )
    wanted_mints = batches if per_dispatch else 1
    if mints != wanted_mints or marked != per_dispatch:
        raise SystemExit(
            f"this code does not produce the {'per-dispatch' if per_dispatch else 'legacy'} "
            f"history: {mints} mint(s) for {batches} batches, patch marker "
            f"{'present' if marked else 'absent'}",
        )

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))


async def _generate_ticket_source_poll_controls(out: Path) -> None:
    """Drive one ticket-poll sweep under the project's controls (KC-2.18): the sweep reads how the
    project distills before it mints anything, the daily budget — one ticket short of the change —
    cuts the second batch away, and the project's model rides in the job. Every older ticket-poll
    history is its legacy half: none carries the marker, so each goes red the moment the read leaves
    ``workflow.patched("ticket-distill-project-controls")``.
    """
    from orchestrator_service.config import settings
    from orchestrator_service.workflows.ticket_source_poll import (
        AGENT_JOB_QUEUE,
        TicketSourcePollSweepInput,
        TicketSourcePollSweepWorkflow,
    )

    batch = max(1, settings.ticket_distill_batch_size)
    tickets = batch + 1
    fakes = _ticket_source_poll_fakes(tickets, daily_budget=batch)

    async def _serve(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        workers = [
            Worker(env.client, task_queue=QUEUE, workflows=[TicketSourcePollSweepWorkflow], activities=fakes),
            Worker(env.client, task_queue=AGENT_JOB_QUEUE, activities=fakes),
        ]
        tasks = [asyncio.create_task(_serve(w)) for w in workers]
        try:
            handle = await env.client.start_workflow(
                TicketSourcePollSweepWorkflow.run, TicketSourcePollSweepInput(),
                id="replay-fixture-ticket-source-poll-controls", task_queue=QUEUE,
            )
            result = await handle.result()
            history = await handle.fetch_history()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    scheduled = _scheduled_activity_types(history)
    marked = _history_carries_marker(history, "ticket-distill-project-controls")
    print(
        f"workflow finished: distilled={result.tickets_distilled} held={result.tickets_held_back} "
        f"scheduled={scheduled} marker={marked} models={_DISTILL_MODELS_SEEN}",
        file=sys.stderr,
    )
    if (
        not marked or scheduled.count("run_ticket_distill") != 1
        or result.tickets_distilled != batch or result.tickets_held_back != 1
        or scheduled.index("ticket_distill_controls") > scheduled.index("mint_ticket_distill_token")
        or _DISTILL_MODELS_SEEN != ["m-project"]
    ):
        raise SystemExit(
            "the project-controls fixture must read the controls before the first mint, hand one "
            f"batch of {batch} and hold one ticket back, with the project's model in the job — run "
            "it from the code where the project controls its distillation",
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))


async def _generate_ticket_source_poll_named(out: Path) -> None:
    """Drive one sweep asked for a NAMED binding and told not to distill (ADR-174 amendment).

    The path a run started by hand takes — the smoke's GitHub leg (17g) is that run: the named
    listing instead of the poll's, the sync, and nothing dispatched to the host. Its commands exist
    only on this input, so this history is what catches the named path losing one of them; the
    legacy and per-dispatch histories hold the scheduled path.

    The generator refuses to write the fixture from code that does not take that path, by reading
    the history rather than trusting the input it sent.
    """
    from orchestrator_service.workflows.ticket_source_poll import (
        TicketSourcePollSweepInput,
        TicketSourcePollSweepWorkflow,
    )

    tickets = 2

    async def _serve(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE,
            workflows=[TicketSourcePollSweepWorkflow],
            activities=_ticket_source_poll_fakes(tickets),
        )
        task = asyncio.create_task(_serve(worker))
        try:
            handle = await env.client.start_workflow(
                TicketSourcePollSweepWorkflow.run,
                TicketSourcePollSweepInput(
                    project_id=_SWEEP_PROJECT, source_ids=["bind-1"], distill=False,
                ),
                id="replay-fixture-ticket-source-poll-named",
                task_queue=QUEUE,
            )
            result = await handle.result()
            history = await handle.fetch_history()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    scheduled = _scheduled_activity_types(history)
    print(f"workflow finished: written={result.tickets_written} activities={scheduled}",
          file=sys.stderr)
    if "list_named_ticket_sources" not in scheduled or "list_ticket_sources_for_poll" in scheduled:
        raise SystemExit(f"this code does not list the named binding by name: {scheduled}")
    if {"mint_ticket_distill_token", "run_ticket_distill"} & set(scheduled):
        raise SystemExit(f"this code distilled on a sweep told not to: {scheduled}")
    if result.tickets_written != tickets:
        raise SystemExit(f"fixture run must write {tickets} tickets, got {result.tickets_written}")

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(history.to_json_dict(), indent=1, sort_keys=True))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario", required=True,
        choices=[
            "legacy-full-forge",
            "legacy-scan-failure",
            "csharp-build-failure", *replay_routed_scan.SCENARIOS,
            "multirepo-full",
            "multirepo-full-v2",
            "multirepo-full-v3", *replay_described_commit.SCENARIOS,
            "task-lifecycle-forge",
            "task-lifecycle-multirepo",
            "task-lifecycle-prompt-failure",
            "analysis-queue",
            "analysis-queue-coalesce",
            "review-groups-blind",
            "review-groups-sighted",
            "review-groups-sighted-two-waves-legacy",
            "review-groups-sighted-two-waves-per-dispatch",
            "review-groups-sighted-checkout",
            "review-groups-sighted-rules-by-name",
            "sync-branches-ok",
            "sync-branches-failed-pass",
            "sync-branches-failed-plan",
            "sync-branches-skips",
            "sync-branches-refresh-reports",
            "ticket-source-poll-legacy",
            "ticket-source-poll-per-dispatch",
            "ticket-source-poll-named-no-distill",
            "ticket-source-poll-project-controls",
            "resolve-review-bases-legacy-unknown",
            "resolve-review-bases-refused",
            "resolve-review-bases-addressed",
            "mr-review-sweep-legacy",
            "mr-review-sweep-recorded",
            "mr-review-sweep-serves-requests",
            "knowledge-review-calibration",
            "knowledge-review-tasks",
        ],
    )
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.scenario.startswith("knowledge-review"):
        asyncio.run(_generate_knowledge_review(
            args.out, scenario=args.scenario.removeprefix("knowledge-review-"),
        ))
    elif args.scenario == "mr-review-sweep-serves-requests":
        asyncio.run(_generate_mr_review_sweep_serves(args.out))
    elif args.scenario.startswith("mr-review-sweep"):
        asyncio.run(_generate_mr_review_sweep(
            args.out, recorded=args.scenario.endswith("-recorded"),
        ))
    elif args.scenario.startswith("resolve-review-bases"):
        asyncio.run(_generate_resolve_review_bases(
            args.out,
            repository_known=args.scenario.endswith("-addressed"),
            marked=not args.scenario.endswith("-legacy-unknown"),
        ))
    elif args.scenario == "ticket-source-poll-named-no-distill":
        asyncio.run(_generate_ticket_source_poll_named(args.out))
    elif args.scenario == "ticket-source-poll-project-controls":
        asyncio.run(_generate_ticket_source_poll_controls(args.out))
    elif args.scenario.startswith("ticket-source-poll"):
        asyncio.run(_generate_ticket_source_poll(
            args.out, per_dispatch=args.scenario.endswith("-per-dispatch"),
        ))
    elif args.scenario.startswith("sync-branches"):
        asyncio.run(_generate_sync_branches(
            args.out,
            sweep_fails=args.scenario.endswith("-failed-pass"),
            plan_fails=args.scenario.endswith("-failed-plan"),
            skips=args.scenario.endswith("-skips"),
            refresh_unread=args.scenario.endswith("-refresh-reports"),
        ))
    elif args.scenario == "review-groups-sighted-checkout":
        asyncio.run(_generate_review_groups(args.out, sighted=True, checkout=True))
    elif args.scenario == "review-groups-sighted-rules-by-name":
        asyncio.run(_generate_review_groups(
            args.out, sighted=True, checkout=True, rules_by_name=True,
        ))
    elif args.scenario.startswith("review-groups-sighted-two-waves"):
        asyncio.run(_generate_review_groups(
            args.out, sighted=True, waves=2,
            per_dispatch=args.scenario.endswith("-per-dispatch"),
        ))
    elif args.scenario.startswith("review-groups"):
        asyncio.run(_generate_review_groups(
            args.out, sighted=args.scenario.endswith("-sighted"),
        ))
    elif args.scenario.startswith("task-lifecycle"):
        asyncio.run(_generate_task_lifecycle(args.scenario, args.out))
    else:
        asyncio.run(_generate(args.scenario, args.out))


if __name__ == "__main__":
    main()
