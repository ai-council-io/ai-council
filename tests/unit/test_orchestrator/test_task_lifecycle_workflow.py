"""Tests for ``TaskLifecycleWorkflow`` (T4.2.b + T4.2.c, ADR-025).

Three layers of behavioural coverage:

1. **Happy paths** — clone succeeds + all four forward signals delivered →
   workflow walks created → analyzing → active → submitted → completed →
   archived and returns terminal output with the full transition list.
2. **Failure modes** (T4.2.b) — agent-side error, transport failure,
   double-fault on persistence — all collapse to ``abandoned``.
3. **Abandon-from-each-state** (T4.2.c) — abandon signal delivered while
   the workflow is waiting in any of the four post-clone states must
   short-circuit to ``abandoned`` and persist the transition.

The activity surface is mocked module-level so tests can fail dispatches
or signal back into the workflow at chosen moments. The Temporal time-
skipping environment keeps the suite fast even with the long-lived
workflow's intra-state waits.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import pytest
from orchestrator_service.activities.discover_local_origin import (
    LocalDiscoveryResult,
)
from orchestrator_service.activities.dispatch_agent import DispatchToAgentResult
from orchestrator_service.activities.forge_credentials import (
    ForgeCredentialResult,
)
from orchestrator_service.activities.persist_forge_identity import (
    PersistForgeIdentityResult,
)
from orchestrator_service.activities.provision_deployment import (
    ProvisionDeploymentResult,
)
from orchestrator_service.activities.update_task import (
    TASK_NOT_FOUND_ERROR_TYPE,
    UpdateTaskStateResult,
)
from orchestrator_service.workflows.task_lifecycle import (
    TaskLifecycleInput,
    TaskLifecycleOutput,
    TaskLifecycleWorkflow,
    TaskRepoSpec,
)
from temporalio import activity
from temporalio.client import WorkflowFailureError, WorkflowHandle
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from tests.waiting import wait_until

QUEUE = "test-task-lifecycle"


# All four forward signals in the order the workflow consumes them.
_FORWARD_SIGNALS = (
    "analysis_complete",
    "mr_created",
    "mr_merged",
    "archive_confirmed",
)


# ---------------------------------------------------------------------------
# Activity mocks. Tests mutate module-level state before invoking ``_run``.
# ---------------------------------------------------------------------------

_dispatch_calls: list[dict[str, Any]] = []
_update_calls: list[dict[str, Any]] = []

_dispatch_response_json: str = ""
_dispatch_error: str = ""
_dispatch_raises: BaseException | None = None
# ADR-033 — local-provider workflow paths.  Single combined activity
# replaces the original two-step build + dispatch (review fix:
# ironclad-mending-finch plan).
_local_bundle_calls: list[dict[str, Any]] = []
_local_bundle_response_json: str = ""
_local_bundle_error: str = ""
_local_bundle_council_error: str = ""
_discover_calls: list[dict[str, Any]] = []
_discover_result: LocalDiscoveryResult = LocalDiscoveryResult()
_persist_forge_calls: list[dict[str, Any]] = []
_persist_forge_raises: bool = False


def _build_bundle_response_json(
    *, stand_path: str = "/var/lib/council-agent/dev/task-1",
    head_sha: str = "abcdef",
) -> str:
    """JSON envelope for a successful FetchLocalBundle response.

    Mirrors ``_build_clone_response_json`` but populates the
    ``fetch_local_bundle`` oneof branch instead of ``clone_repo``.
    """
    return json.dumps({
        "request_id": "req-1",
        "error": "",
        "fetch_local_bundle": {
            "stand_path": stand_path,
            "head_sha": head_sha,
        },
    })


def _build_clone_response_json(
    *, stand_path: str = "/var/lib/council-agent/dev/task-1",
    head_sha: str = "abcdef",
) -> str:
    return json.dumps({
        "request_id": "req-1",
        "error": "",
        "clone_repo": {
            "stand_path": stand_path,
            "head_sha": head_sha,
        },
    })


@activity.defn(name="dispatch_to_agent")
async def mock_dispatch(
    vm_id: str,
    rpc_request_json: str,
    timeout_seconds: int = 0,
) -> DispatchToAgentResult:
    _dispatch_calls.append({
        "vm_id": vm_id,
        "rpc_request_json": rpc_request_json,
        "timeout_seconds": timeout_seconds,
    })
    if _dispatch_raises is not None:
        raise _dispatch_raises
    return DispatchToAgentResult(
        rpc_response_json=_dispatch_response_json,
        error=_dispatch_error,
    )


@activity.defn(name="dispatch_local_bundle")
async def mock_dispatch_local_bundle(
    vm_id: str,
    rpc_request_json: str,
    repository_url: str,
    branch: str,
    agent_timeout_seconds: int = 0,
) -> DispatchToAgentResult:
    _local_bundle_calls.append({
        "vm_id": vm_id,
        "rpc_request_json": rpc_request_json,
        "repository_url": repository_url,
        "branch": branch,
        "agent_timeout_seconds": agent_timeout_seconds,
    })
    return DispatchToAgentResult(
        rpc_response_json=_local_bundle_response_json,
        error=_local_bundle_error,
        council_error=_local_bundle_council_error,
    )


@activity.defn(name="discover_local_origin")
async def mock_discover(
    repository_url: str, user_id: str, branch: str,
) -> LocalDiscoveryResult:
    _discover_calls.append({
        "repository_url": repository_url,
        "user_id": user_id,
        "branch": branch,
    })
    return _discover_result


@activity.defn(name="get_forge_push_credential")
async def mock_get_forge_push_credential(
    user_id: str,
    provider: str,
    provider_repo_id: str,
    canonical_url: str = "",
) -> ForgeCredentialResult:
    # Tests do not exercise the cred mint surface itself; return empty
    # creds so the workflow's CloneRepoRequest carries no token (the
    # mock_dispatch ignores the field anyway).
    #
    # ``canonical_url`` is defaulted to mirror the real activity: the
    # workflow now passes the repo URL so forge-service can refuse to mint a
    # token for a different GitLab instance than the repository lives on.
    _ = (user_id, provider, provider_repo_id, canonical_url)
    return ForgeCredentialResult()


@activity.defn(name="persist_forge_identity")
async def mock_persist_forge_identity(
    project_id: str, provider: str, canonical_url: str, provider_repo_id: str,
) -> PersistForgeIdentityResult:
    _persist_forge_calls.append({
        "project_id": project_id,
        "provider": provider,
        "canonical_url": canonical_url,
        "provider_repo_id": provider_repo_id,
    })
    if _persist_forge_raises:
        raise RuntimeError("simulated persist outage")
    return PersistForgeIdentityResult(persisted=True)



# Deployment provisioning runs right after CloneRepo. These tests care about the
# lifecycle, not the provisioning, so the mock records that it was CALLED with
# the task's identity and returns "nothing configured" — the common case for a
# project with no deployment section.
_provision_calls: list[dict[str, str]] = []


@activity.defn(name="provision_task_deployment")
async def mock_provision(
    task_id: str, project_id: str, vm_id: str,
) -> ProvisionDeploymentResult:
    _provision_calls.append(
        {"task_id": task_id, "project_id": project_id, "vm_id": vm_id},
    )
    return ProvisionDeploymentResult()


@activity.defn(name="update_task_state")
async def mock_update(
    task_id: str,
    status: str = "",
    base_commit: str = "",
    stand_path: str = "",
    error_message: str = "",
    repo_state_json: str = "",
) -> UpdateTaskStateResult:
    _update_calls.append({
        "repo_state_json": repo_state_json,
        "task_id": task_id,
        "status": status,
        "base_commit": base_commit,
        "stand_path": stand_path,
        "error_message": error_message,
    })
    return UpdateTaskStateResult(
        task_id=task_id,
        status=status or "created",
        base_commit=base_commit,
        stand_path=stand_path,
    )


@pytest.fixture(autouse=True)
def _reset_state() -> None:
    global _dispatch_response_json, _dispatch_error, _dispatch_raises
    global _local_bundle_response_json, _local_bundle_error
    global _local_bundle_council_error
    global _discover_result, _persist_forge_raises
    _dispatch_calls.clear()
    _update_calls.clear()
    _local_bundle_calls.clear()
    _discover_calls.clear()
    _persist_forge_calls.clear()
    _provision_calls.clear()
    _dispatch_response_json = _build_clone_response_json()
    _dispatch_error = ""
    _dispatch_raises = None
    _local_bundle_response_json = _build_bundle_response_json()
    _local_bundle_error = ""
    _local_bundle_council_error = ""
    _discover_result = LocalDiscoveryResult()
    _persist_forge_raises = False


def _input(**overrides: Any) -> TaskLifecycleInput:
    base: dict[str, Any] = {
        "task_id": "task-1",
        "vm_id": "vm-1",
        "canonical_url": "https://github.com/acme/alpha.git",
        "branch": "feat/foo",
    }
    base.update(overrides)
    return TaskLifecycleInput(**base)


async def _wait_until_status(
    handle: WorkflowHandle, target_status: str,
) -> None:
    """Poll the mock-update log until the workflow has persisted ``target_status``.

    Replaces a fragile ``asyncio.sleep`` between signal sends — sleeps in
    time-skipping mode advance virtual time but do not yield real ticks
    to let the worker drain the activity queue. This loop yields the real
    event loop until the activity was actually called.

    The budget is time, not a count of polls: what is awaited runs in the Temporal test server
    and its worker, which a loaded machine slows far more than it slows this loop. The twin in
    `test_task_lifecycle_chat.py` failed exactly so on 2026-08-24, counted as 200 polls.
    """
    _ = handle  # reserved for future "query workflow status" pivot
    await wait_until(
        lambda: any(c["status"] == target_status for c in _update_calls),
        f"the workflow to persist status={target_status}",
        evidence=lambda: {"update_calls": [c["status"] for c in _update_calls]},
    )


async def _run_full_chain(
    env: WorkflowEnvironment,
    inp: TaskLifecycleInput,
    *,
    workflow_id: str,
) -> TaskLifecycleOutput:
    """Drive the workflow through every forward signal to ``archived``.

    Sends the four signals (analysis_complete, mr_created, mr_merged,
    archive_confirmed) in order, waiting after each one for the
    corresponding state-update activity to record before sending the
    next. This mirrors how a real chain of upstream systems would
    interleave with the workflow's polling loop.
    """
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[TaskLifecycleWorkflow],
        activities=[mock_dispatch, mock_update, mock_provision],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        handle = await env.client.start_workflow(
            TaskLifecycleWorkflow.run,
            inp,
            id=workflow_id,
            task_queue=QUEUE,
        )
        # First persist is `analyzing` after CloneRepo.
        await _wait_until_status(handle, "analyzing")
        # Walk the four forward signals + their wait points.
        await handle.signal(TaskLifecycleWorkflow.analysis_complete)
        await _wait_until_status(handle, "active")
        await handle.signal(TaskLifecycleWorkflow.mr_created)
        await _wait_until_status(handle, "submitted")
        await handle.signal(TaskLifecycleWorkflow.mr_merged)
        await _wait_until_status(handle, "completed")
        await handle.signal(TaskLifecycleWorkflow.archive_confirmed)
        return await handle.result()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _run_with_pre_signal(
    env: WorkflowEnvironment,
    inp: TaskLifecycleInput,
    *,
    start_signal: str,
    workflow_id: str,
) -> TaskLifecycleOutput:
    """Start the workflow with one signal pre-delivered as the first event.

    Used for ``test_abandon_before_dispatch_skips_clone`` and the
    abandon-from-each-state suite where ``start_signal`` carries the
    abandon, optionally after several forward signals are sent
    sequentially.
    """
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[TaskLifecycleWorkflow],
        activities=[mock_dispatch, mock_update, mock_provision],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        handle = await env.client.start_workflow(
            TaskLifecycleWorkflow.run,
            inp,
            id=workflow_id,
            task_queue=QUEUE,
            start_signal=start_signal,
        )
        return await handle.result()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _run_with_abandon_after(
    env: WorkflowEnvironment,
    inp: TaskLifecycleInput,
    *,
    forward_signals: tuple[str, ...],
    workflow_id: str,
) -> TaskLifecycleOutput:
    """Drive the workflow through ``forward_signals`` then send abandon.

    After each forward signal we wait for the corresponding state-update
    activity to record so abandon arrives in a deterministic state, not a
    race against the wait_condition wake-up.
    """
    # Maps signal name → state we expect persisted afterwards.
    _expected_state = {
        "analysis_complete": "active",
        "mr_created": "submitted",
        "mr_merged": "completed",
    }

    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[TaskLifecycleWorkflow],
        activities=[mock_dispatch, mock_update, mock_provision],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        handle = await env.client.start_workflow(
            TaskLifecycleWorkflow.run,
            inp,
            id=workflow_id,
            task_queue=QUEUE,
        )
        await _wait_until_status(handle, "analyzing")
        for sig in forward_signals:
            await handle.signal(getattr(TaskLifecycleWorkflow, sig))
            await _wait_until_status(handle, _expected_state[sig])
        # ``analyzing → active`` is an unconditional auto-advance (post-L11).
        # With no forward signals the abandon would otherwise race that
        # transition and sometimes land in ``analyzing``; wait for the
        # auto-advanced state so abandon arrives deterministically from
        # ``active``.
        if not forward_signals:
            await _wait_until_status(handle, "active")
        await handle.signal(TaskLifecycleWorkflow.abandon)
        return await handle.result()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# ---------------------------------------------------------------------------
# Happy path: full forward chain
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestForwardChain:
    async def test_full_chain_reaches_archived(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_full_chain(env, _input(), workflow_id="test-full")

        assert out.task_id == "task-1"
        assert out.final_status == "archived"
        assert out.abandoned is False
        assert out.error == ""
        assert out.transitions == [
            "analyzing", "active", "submitted", "completed", "archived",
        ]
        # base_commit / stand_path persisted at clone time and survive
        # through the chain (subsequent updates pass empty strings).
        assert out.base_commit == "abcdef"
        assert out.stand_path == "/var/lib/council-agent/dev/task-1"

        # Dispatch ran exactly once (CloneRepo) — no further agent calls
        # in this skeleton's forward path.
        assert len(_dispatch_calls) == 1
        sent = _dispatch_calls[0]
        assert sent["vm_id"] == "vm-1"
        envelope = json.loads(sent["rpc_request_json"])
        clone_branch = envelope.get("cloneRepo") or envelope.get("clone_repo")
        assert clone_branch is not None
        assert (
            clone_branch.get("canonicalUrl")
            or clone_branch.get("canonical_url")
        ) == "https://github.com/acme/alpha.git"
        assert clone_branch.get("branch") == "feat/foo"

        # Five state-service updates: analyzing, active, submitted,
        # completed, archived.
        statuses = [u["status"] for u in _update_calls]
        assert statuses == [
            "analyzing", "active", "submitted", "completed", "archived",
        ]

    async def test_base_branch_forwarded_into_clone_repo(self) -> None:
        """Finding #1 plumbing (Task #11): a non-empty ``base_branch`` on
        the workflow input must reach ``CloneRepoRequest.base_branch`` so
        the agent clones the base then ``checkout -b <feature>``.  Without
        this the agent would ``git clone --branch=<feature>`` and fail
        with "remote branch not found"."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run_full_chain(
                env,
                _input(branch="feat/foo", base_branch="main"),
                workflow_id="test-base-branch",
            )

        assert len(_dispatch_calls) == 1
        envelope = json.loads(_dispatch_calls[0]["rpc_request_json"])
        clone = envelope.get("cloneRepo") or envelope.get("clone_repo")
        assert clone is not None
        assert clone.get("branch") == "feat/foo"
        assert (clone.get("baseBranch") or clone.get("base_branch")) == "main"

    async def test_advances_through_analyzing_without_external_signal(
        self,
    ) -> None:
        """Regression guard: ``analyzing → active`` must auto-advance.

        L11 was removed in the dev-assist roadmap (Stage 3.1, 2026-04-11)
        and nothing in the system emits ``analysis_complete`` any more —
        the only source used to be the T11 hot pipeline, which no longer
        exists. If a future refactor accidentally re-introduces a
        ``wait_condition`` on ``self._analysis_complete`` here, every
        task in production hangs in ``analyzing`` forever and is
        eventually marked ``abandoned`` by the heartbeat-timeout. This
        test pins that down: walk the workflow forward without ever
        sending ``analysis_complete``, expect the next persisted state
        to be ``active``.

        The 2026-04-27 incident this guards against: a real user task
        sat in ``analyzing`` indefinitely after a successful clone
        because the wait was still in place from the original T4.2.b
        skeleton.
        """
        async def _worker_run(w: Worker) -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await w.run()

        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[TaskLifecycleWorkflow],
                activities=[mock_dispatch, mock_update, mock_provision],
            )
            task = asyncio.create_task(_worker_run(worker))
            try:
                handle = await env.client.start_workflow(
                    TaskLifecycleWorkflow.run,
                    _input(),
                    id="test-auto-advance-from-analyzing",
                    task_queue=QUEUE,
                )
                # The wait we deliberately do NOT precede with any
                # forward signal. If the regression returns, this
                # never resolves and the test times out — which is
                # exactly the failure mode in production.
                await _wait_until_status(handle, "active")
                # Workflow now blocks at the next legitimate signal
                # (``mr_created`` from P8.5 create-MR UX). Cancel via
                # abandon so the helper task drains cleanly.
                await handle.signal(TaskLifecycleWorkflow.abandon)
                out = await handle.result()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        assert out.transitions[:2] == ["analyzing", "active"]
        statuses = [u["status"] for u in _update_calls]
        assert statuses[:2] == ["analyzing", "active"]

    async def test_clone_response_camelcase_decoded(self) -> None:
        global _dispatch_response_json
        _dispatch_response_json = json.dumps({
            "requestId": "req-1",
            "error": "",
            "cloneRepo": {
                "standPath": "/some/path",
                "headSha": "deadbeef",
            },
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_full_chain(env, _input(), workflow_id="test-camel")
        assert out.base_commit == "deadbeef"
        assert out.stand_path == "/some/path"


# ---------------------------------------------------------------------------
# Clone-time failures still fall back to abandoned cleanly
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCloneFailures:
    async def test_agent_error_translates_to_abandoned(self) -> None:
        global _dispatch_error
        _dispatch_error = "git clone failed: branch not found"

        async def _worker_run(w: Worker) -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await w.run()

        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[TaskLifecycleWorkflow],
                activities=[mock_dispatch, mock_update, mock_provision],
            )
            task = asyncio.create_task(_worker_run(worker))
            try:
                out = await env.client.execute_workflow(
                    TaskLifecycleWorkflow.run,
                    _input(),
                    id="test-agent-error",
                    task_queue=QUEUE,
                )
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        assert out.abandoned is True
        assert out.final_status == "abandoned"
        assert "branch not found" in out.error
        assert "agent:" in out.error
        # The clone-failure path persists abandoned without first
        # persisting analyzing — workflow exits before reaching the
        # forward loop.
        statuses = [u["status"] for u in _update_calls]
        assert statuses == ["abandoned"]

    async def test_transport_failure_translates_to_abandoned(self) -> None:
        global _dispatch_raises
        _dispatch_raises = RuntimeError("transport down")

        async def _worker_run(w: Worker) -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await w.run()

        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[TaskLifecycleWorkflow],
                activities=[mock_dispatch, mock_update, mock_provision],
            )
            task = asyncio.create_task(_worker_run(worker))
            try:
                out = await env.client.execute_workflow(
                    TaskLifecycleWorkflow.run,
                    _input(),
                    id="test-transport",
                    task_queue=QUEUE,
                )
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        assert out.abandoned is True
        assert "dispatch failed" in out.error


# ---------------------------------------------------------------------------
# Abandon at every wait point in the forward chain
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestAbandonFromEachState:
    async def test_abandon_before_dispatch_skips_clone(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_with_pre_signal(
                env, _input(),
                start_signal="abandon",
                workflow_id="test-abandon-pre",
            )
        assert out.abandoned is True
        assert out.transitions == ["abandoned"]
        assert len(_dispatch_calls) == 0
        assert [u["status"] for u in _update_calls] == ["abandoned"]

    async def test_abandon_from_active_no_forward_signal(self) -> None:
        """``analyzing → active`` is auto-advance after L11 removal: no
        ``analysis_complete`` source exists in the system any more, so the
        workflow does not block on it. An abandon issued after clone
        therefore lands in ``active`` (not ``analyzing``) — formerly this
        test was ``test_abandon_from_analyzing`` and asserted a transient
        ``analyzing`` state that no longer exists. See
        ``test_advances_through_analyzing_without_external_signal`` for
        the corresponding forward-progress regression guard.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_with_abandon_after(
                env, _input(),
                forward_signals=(),
                workflow_id="test-abandon-after-clone",
            )
        assert out.abandoned is True
        assert out.transitions == ["analyzing", "active", "abandoned"]
        statuses = [u["status"] for u in _update_calls]
        assert statuses == ["analyzing", "active", "abandoned"]

    async def test_abandon_from_active(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_with_abandon_after(
                env, _input(),
                forward_signals=("analysis_complete",),
                workflow_id="test-abandon-active",
            )
        assert out.abandoned is True
        assert out.transitions == ["analyzing", "active", "abandoned"]

    async def test_abandon_from_submitted(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_with_abandon_after(
                env, _input(),
                forward_signals=("analysis_complete", "mr_created"),
                workflow_id="test-abandon-submitted",
            )
        assert out.abandoned is True
        assert out.transitions == [
            "analyzing", "active", "submitted", "abandoned",
        ]

    async def test_abandon_from_completed(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_with_abandon_after(
                env, _input(),
                forward_signals=(
                    "analysis_complete", "mr_created", "mr_merged",
                ),
                workflow_id="test-abandon-completed",
            )
        assert out.abandoned is True
        assert out.transitions == [
            "analyzing", "active", "submitted", "completed", "abandoned",
        ]


# ---------------------------------------------------------------------------
# Out-of-order signals — workflow ignores forward signals for already-passed
# states. Sticky semantics mean the workflow won't replay an old transition
# but also won't get stuck if the next-in-line signal arrives early.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestSignalOrdering:
    async def test_early_signals_are_consumed_when_workflow_arrives(self) -> None:
        """All four forward signals delivered before the workflow has had a
        chance to process even ``analyzing`` are still consumed in order."""
        async def _worker_run(w: Worker) -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await w.run()

        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[TaskLifecycleWorkflow],
                activities=[mock_dispatch, mock_update, mock_provision],
            )
            task = asyncio.create_task(_worker_run(worker))
            try:
                # Pre-deliver all four forward signals via start_signal +
                # subsequent signal calls; Temporal preserves arrival order
                # but the workflow only consumes them when it reaches each
                # corresponding wait point.
                handle = await env.client.start_workflow(
                    TaskLifecycleWorkflow.run,
                    _input(),
                    id="test-early-signals",
                    task_queue=QUEUE,
                    start_signal="analysis_complete",
                )
                for sig in _FORWARD_SIGNALS[1:]:
                    await handle.signal(getattr(TaskLifecycleWorkflow, sig))
                out = await handle.result()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        assert out.abandoned is False
        assert out.final_status == "archived"
        assert out.transitions == [
            "analyzing", "active", "submitted", "completed", "archived",
        ]


# ---------------------------------------------------------------------------
# Input validation guards still surface as WorkflowFailureError
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestInputValidation:
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("task_id", ""),
            ("vm_id", ""),
            ("canonical_url", ""),
            ("branch", ""),
        ],
    )
    async def test_missing_required_field_raises(
        self, field: str, value: str,
    ) -> None:
        async def _worker_run(w: Worker) -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await w.run()

        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[TaskLifecycleWorkflow],
                activities=[mock_dispatch, mock_update, mock_provision],
            )
            task = asyncio.create_task(_worker_run(worker))
            try:
                with pytest.raises(WorkflowFailureError):
                    await env.client.execute_workflow(
                        TaskLifecycleWorkflow.run,
                        _input(**{field: value}),
                        id=f"test-missing-{field}",
                        task_queue=QUEUE,
                    )
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


# ---------------------------------------------------------------------------
# Task-deleted race path (review fix, 2026-04-24)
# ---------------------------------------------------------------------------


# When the mock_update raises a non-retryable TaskNotFound, we want to
# confirm the workflow exits with ``deleted=True`` instead of failing.
# Because the mock raises *every* time it's called, the workflow sees the
# NOT_FOUND at its very first update attempt (the analyzing write after
# CloneRepo) in one test, and for a downstream transition in another.


@activity.defn(name="update_task_state")
async def mock_update_not_found(
    task_id: str,
    status: str = "",
    base_commit: str = "",
    stand_path: str = "",
    error_message: str = "",
    repo_state_json: str = "",
) -> UpdateTaskStateResult:
    """Always raise the non-retryable ``TaskNotFound`` ApplicationError.

    Mirrors what ``update_task_state`` does when state-service replies
    ``NOT_FOUND`` — the real activity translates
    ``grpclib.GRPCError(status=NOT_FOUND)`` into
    ``ApplicationError(non_retryable=True, type=TASK_NOT_FOUND_ERROR_TYPE)``.
    Tests exercise the workflow's reaction to that signal, not the
    grpc → ApplicationError translation (that lives in
    ``test_update_task_activity.py``).
    """
    _ = (task_id, status, base_commit, stand_path, error_message)
    raise ApplicationError(
        f"Task {task_id} not found",
        type=TASK_NOT_FOUND_ERROR_TYPE,
        non_retryable=True,
    )


@pytest.mark.asyncio
class TestTaskDeletedRace:
    async def test_not_found_at_analyzing_write_exits_deleted(self) -> None:
        """CloneRepo succeeds, but the row is gone before the analyzing write."""

        async def _worker_run(w: Worker) -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await w.run()

        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[TaskLifecycleWorkflow],
                activities=[mock_dispatch, mock_update_not_found],
            )
            task = asyncio.create_task(_worker_run(worker))
            try:
                out: TaskLifecycleOutput = await env.client.execute_workflow(
                    TaskLifecycleWorkflow.run,
                    _input(),
                    id="test-deleted-at-analyzing",
                    task_queue=QUEUE,
                )
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        # Workflow must NOT fail (which would leave a Failed workflow that
        # needs manual cleanup). It exits with ``deleted=True`` instead.
        assert out.final_status == "deleted"
        assert out.deleted is True
        assert out.abandoned is False
        assert "deleted" in out.error.lower()
        # transitions doesn't contain ``analyzing`` because the write
        # never landed; it contains the terminal ``deleted`` marker.
        assert "analyzing" not in out.transitions
        assert "deleted" in out.transitions


# ---------------------------------------------------------------------------
# Signal-name consistency (review fix)
# ---------------------------------------------------------------------------


class TestSignalNameConsistency:
    """Guard against silent drift between ``task_mr_poll`` sweep and
    ``TaskLifecycleWorkflow``.

    The sweep sends ``mr_merged`` as a string literal via
    ``get_external_workflow_handle``; if someone renames the
    ``@workflow.signal`` handler without updating the string, the signal
    would fail to dispatch and Temporal would just log a warning — a
    silent regression that no test caught until this one.
    """

    def test_mr_merged_signal_name_matches_workflow_handler(self) -> None:
        from orchestrator_service.workflows.task_mr_poll import (
            _MR_MERGED_SIGNAL,
        )

        # Both sides resolve to the same "mr_merged" string.  If this
        # assertion ever fires, rename one side (and update this test
        # if the rename is intentional).
        assert TaskLifecycleWorkflow.mr_merged.__name__ == _MR_MERGED_SIGNAL

    def test_task_workflow_id_helper_shared(self) -> None:
        """task_workflow_id is the single source of the lifecycle id.

        The servicer (for StartTaskLifecycle + AbandonTask) and the
        sweep (for signal fan-out) must use the SAME helper so the
        generated id is identical.  This test verifies that a stable
        reference is importable from the shared module.
        """
        from orchestrator_service.task_ids import task_workflow_id

        assert task_workflow_id("abc") == "task-lifecycle-abc"


# ---------------------------------------------------------------------------
# ADR-033 — provider=local fork tests
# ---------------------------------------------------------------------------


_LOCAL_ACTIVITIES = [
    mock_dispatch,
    mock_dispatch_local_bundle,
    mock_discover,
    mock_get_forge_push_credential,
    mock_persist_forge_identity,
    mock_provision,
    mock_update,
]


async def _run_until_analyzing(
    env: WorkflowEnvironment, inp: TaskLifecycleInput, *, workflow_id: str,
) -> TaskLifecycleOutput:
    """Drive the workflow only as far as ``analyzing`` then abandon.

    Tests for the local-fork branches assert on what dispatch was used +
    what state the workflow persisted, NOT on the post-analyzing chain
    that the existing happy-path tests already cover.
    """
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[TaskLifecycleWorkflow],
        activities=_LOCAL_ACTIVITIES,
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        handle = await env.client.start_workflow(
            TaskLifecycleWorkflow.run,
            inp,
            id=workflow_id,
            task_queue=QUEUE,
        )
        await _wait_until_status(handle, "analyzing")
        # Abandon to terminate the workflow cleanly so the test can
        # await its result without driving the full forward chain.
        await handle.signal(TaskLifecycleWorkflow.abandon)
        return await handle.result()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
class TestLocalProviderFork:
    async def test_path_a_origin_match_uses_unary_dispatch(self) -> None:
        """Discovery returns a forge match → workflow uses CloneRepo path A."""
        global _discover_result
        # Origin is a scp-like SSH remote (the agent refuses to clone those);
        # the match supplies the forge's HTTPS canonical URL, which Path A must
        # use for BOTH the clone and the persist.
        _discover_result = LocalDiscoveryResult(
            origin_url="git@gl.example.test:team/repo.git",
            matched_provider="gitlab",
            matched_repo_id="42",
            matched_installation_id="i1",
            matched_canonical_url="https://gl.example.test/team/repo.git",
            head_sha="abcdef",
        )

        inp = _input(
            provider="local",
            project_name="ai_council",
            user_id="u1",
            repository_url="/projects/ai_council",
            canonical_url="local://uuid",
            project_id="p-1",
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run_until_analyzing(env, inp, workflow_id="task-lifecycle-task-1")

        assert len(_discover_calls) == 1
        # Tier 1: Path A also persists the discovered forge identity back to the
        # project row (best-effort) so push/MR is unblocked on later tasks —
        # persisting the HTTPS canonical, NOT the raw SSH origin.
        assert len(_persist_forge_calls) == 1
        assert _persist_forge_calls[0] == {
            "project_id": "p-1",
            "provider": "gitlab",
            "canonical_url": "https://gl.example.test/team/repo.git",
            "provider_repo_id": "42",
        }
        # Path A — unary dispatch was used; combined-bundle activity was NOT.
        assert len(_dispatch_calls) == 1
        assert len(_local_bundle_calls) == 0
        # The unary CloneRepo carried the resolved origin URL, not the
        # synthetic local:// sentinel.
        sent = json.loads(_dispatch_calls[0]["rpc_request_json"])
        clone = sent.get("cloneRepo") or sent.get("clone_repo") or {}
        assert clone.get("canonicalUrl") or clone.get("canonical_url") == \
            "https://gl.example.test/team/repo.git"
        # project_name rides CloneRepo so the agent stamps AI_COUNCIL_PROJECT_NAME
        # into .claude/settings.json env (convention-hook project resolution).
        assert (clone.get("projectName") or clone.get("project_name")) == "ai_council"

    async def test_path_a_persist_failure_does_not_abort_task(self) -> None:
        """Tier 1 persist is best-effort — a persist outage must NOT abandon the
        task; the clone (Path A unary dispatch) still proceeds."""
        global _discover_result, _persist_forge_raises
        _discover_result = LocalDiscoveryResult(
            origin_url="git@gl.example.test:team/repo.git",
            matched_provider="gitlab",
            matched_repo_id="42",
            matched_installation_id="i1",
            matched_canonical_url="https://gl.example.test/team/repo.git",
            head_sha="abcdef",
        )
        _persist_forge_raises = True

        inp = _input(
            provider="local",
            project_name="ai_council",
            user_id="u1",
            repository_url="/projects/ai_council",
            canonical_url="local://uuid",
            project_id="p-1",
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run_until_analyzing(env, inp, workflow_id="task-lifecycle-task-1")

        # Persist was attempted (and failed; ``maximum_attempts=2`` may retry),
        # but the clone dispatch still ran — the task was NOT abandoned.
        assert len(_persist_forge_calls) >= 1
        assert len(_dispatch_calls) == 1
        assert len(_local_bundle_calls) == 0

    async def test_path_b_no_match_uses_combined_bundle_activity(self) -> None:
        """No forge match → workflow uses combined dispatch_local_bundle activity."""
        global _discover_result
        _discover_result = LocalDiscoveryResult(
            origin_url="",  # no origin discovered
            head_sha="aaa",
        )

        inp = _input(
            provider="local",
            project_name="scratch",
            repository_url="/projects/scratch",
            user_id="u1",
            canonical_url="local://uuid",
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run_until_analyzing(env, inp, workflow_id="task-lifecycle-task-1")

        assert len(_discover_calls) == 1
        # Combined activity was used; unary CloneRepo was NOT.
        assert len(_local_bundle_calls) == 1
        assert len(_dispatch_calls) == 0
        # The activity received the canonical repository_url + branch
        # so it can rebuild the bundle on retry.
        assert _local_bundle_calls[0]["repository_url"] == "/projects/scratch"
        assert _local_bundle_calls[0]["branch"] == inp.branch
        # The dispatched RpcRequest carried a fetch_local_bundle op.
        sent = json.loads(_local_bundle_calls[0]["rpc_request_json"])
        assert "fetchLocalBundle" in sent or "fetch_local_bundle" in sent
        # project_name rides the local-bundle op too (the path MOST workspace
        # tasks take) so the agent can stamp AI_COUNCIL_PROJECT_NAME into the
        # task's .claude/settings.json env for the convention hooks.
        bundle = sent.get("fetchLocalBundle") or sent.get("fetch_local_bundle") or {}
        assert (bundle.get("projectName") or bundle.get("project_name")) == "scratch"

    async def test_path_b_new_branch_bundles_base_and_carries_base_branch(self) -> None:
        """New-branch local task: the bundle is built from ``base_branch`` (the
        feature ref does not exist yet), and the op carries ``base_branch`` so the
        agent cuts the feature branch locally — the fix for the 'unknown branch'
        bundle-build failure."""
        global _discover_result
        _discover_result = LocalDiscoveryResult(origin_url="", head_sha="aaa")

        inp = _input(
            provider="local",
            project_name="scratch",
            repository_url="/projects/scratch",
            user_id="u1",
            canonical_url="local://uuid",
            branch="feature/new-thing",
            base_branch="stable",
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run_until_analyzing(env, inp, workflow_id="task-lifecycle-task-1")

        assert len(_local_bundle_calls) == 1
        # The bundle ref is the BASE (it exists), NOT the new feature ref.
        assert _local_bundle_calls[0]["branch"] == "stable"
        sent = json.loads(_local_bundle_calls[0]["rpc_request_json"])
        bundle = sent.get("fetchLocalBundle") or sent.get("fetch_local_bundle") or {}
        # The op carries the feature branch + the base so the agent cuts it.
        assert bundle.get("branch") == "feature/new-thing"
        assert (bundle.get("baseBranch") or bundle.get("base_branch")) == "stable"

    async def test_bundle_dispatch_failure_abandons(self) -> None:
        """A failing combined-bundle dispatch collapses cleanly to abandoned.

        The activity returns the bundle-build refusal in
        ``DispatchToAgentResult.council_error`` (as the real activity does —
        ``test_dispatch_local_bundle_activity``); Council refused before
        anything reached the agent, so the task's error does not blame it.
        """
        global _discover_result, _local_bundle_response_json
        global _local_bundle_council_error
        _discover_result = LocalDiscoveryResult()
        _local_bundle_response_json = ""
        _local_bundle_council_error = (
            "bundle build: git bundle failed (exit=128): bad ref"
        )

        inp = _input(
            provider="local",
            project_name="broken",
            repository_url="/projects/broken",
            user_id="u1",
            canonical_url="local://uuid",
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            async def _worker_run(w: Worker) -> None:
                with contextlib.suppress(asyncio.CancelledError):
                    await w.run()

            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[TaskLifecycleWorkflow],
                activities=_LOCAL_ACTIVITIES,
            )
            task = asyncio.create_task(_worker_run(worker))
            try:
                handle = await env.client.start_workflow(
                    TaskLifecycleWorkflow.run,
                    inp,
                    id="task-lifecycle-task-1",
                    task_queue=QUEUE,
                )
                result = await handle.result()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        assert result.abandoned is True
        assert result.error == (
            "bundle build: git bundle failed (exit=128): bad ref"
        )
        assert "agent" not in result.error
        # The combined activity ran (and reported the build failure
        # in-band); unary CloneRepo did NOT.
        assert len(_local_bundle_calls) == 1
        assert len(_dispatch_calls) == 0

    async def test_local_provider_requires_repository_url(self) -> None:
        """Empty repository_url on a local task is non-retryable misuse."""
        inp = _input(
            provider="local",
            project_name="ok",
            repository_url="",
            user_id="u1",
            canonical_url="local://uuid",
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            async def _worker_run(w: Worker) -> None:
                with contextlib.suppress(asyncio.CancelledError):
                    await w.run()

            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[TaskLifecycleWorkflow],
                activities=_LOCAL_ACTIVITIES,
            )
            task = asyncio.create_task(_worker_run(worker))
            try:
                handle = await env.client.start_workflow(
                    TaskLifecycleWorkflow.run,
                    inp,
                    id="task-lifecycle-task-1",
                    task_queue=QUEUE,
                )
                with pytest.raises(WorkflowFailureError) as exc_info:
                    await handle.result()
                assert isinstance(exc_info.value.cause, ApplicationError)
                assert "repository_url" in str(exc_info.value.cause)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


def _build_multi_clone_response_json(
    *, stand_path: str = "/var/lib/council-agent/dev/task-1",
    repo_results: list[dict] | None = None,
) -> str:
    """CloneRepo envelope with per-repo results (ADR-046, M5.1)."""
    return json.dumps({
        "request_id": "req-1",
        "error": "",
        "clone_repo": {
            "stand_path": stand_path,
            "head_sha": (repo_results or [{}])[0].get("head_sha", ""),
            "repo_results": repo_results or [],
        },
    })


@pytest.mark.asyncio
class TestMultiRepoPrepare:
    """ADR-046 (M5.1.c): 2+ repos → container stand + repo_state."""

    async def test_two_forge_repos_single_clone_dispatch(self) -> None:
        global _dispatch_response_json
        _dispatch_response_json = _build_multi_clone_response_json(
            stand_path="/var/lib/council-agent/dev/task-1",
            repo_results=[
                {"name": "api", "head_sha": "sha-a", "base_branch_used": "main"},
                {"name": "web", "head_sha": "sha-b", "base_branch_used": "develop"},
            ],
        )
        inp = _input(repos=[
            TaskRepoSpec(name="api", provider="gitlab",
                         canonical_url="https://gl/x/api.git",
                         provider_repo_id="1", default_branch="main"),
            TaskRepoSpec(name="web", provider="gitlab",
                         canonical_url="https://gl/x/web.git",
                         provider_repo_id="2", default_branch="develop"),
        ])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run_until_analyzing(env, inp, workflow_id="wf-multi-1")

        # ONE CloneRepo dispatch carrying both specs.
        assert len(_dispatch_calls) == 1
        req = json.loads(_dispatch_calls[0]["rpc_request_json"])
        body = req.get("clone_repo") or req.get("cloneRepo")
        specs = body.get("repos") or body.get("repos", [])
        assert [s["name"] for s in specs] == ["api", "web"]
        assert not _local_bundle_calls
        # Persisted: analyzing + container stand + first-repo head + state.
        analyzing = next(c for c in _update_calls if c["status"] == "analyzing")
        assert analyzing["base_commit"] == "sha-a"
        assert analyzing["stand_path"] == "/var/lib/council-agent/dev/task-1"
        state = json.loads(analyzing["repo_state_json"])
        assert state == {
            "api": {"base_commit": "sha-a", "base_branch": "main"},
            "web": {"base_commit": "sha-b", "base_branch": "develop"},
        }

    async def test_mixed_local_repo_goes_through_bundle(self) -> None:
        global _dispatch_response_json, _local_bundle_response_json
        _dispatch_response_json = _build_multi_clone_response_json(
            repo_results=[
                {"name": "api", "head_sha": "sha-a", "base_branch_used": "main"},
            ],
        )
        _local_bundle_response_json = _build_bundle_response_json(
            stand_path="/var/lib/council-agent/dev/task-1", head_sha="sha-l",
        )
        inp = _input(repos=[
            TaskRepoSpec(name="api", provider="gitlab",
                         canonical_url="https://gl/x/api.git",
                         provider_repo_id="1", default_branch="main"),
            TaskRepoSpec(name="lib", provider="local",
                         local_path="/projects/lib", default_branch="main"),
        ])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run_until_analyzing(env, inp, workflow_id="wf-multi-2")

        assert len(_dispatch_calls) == 1
        assert len(_local_bundle_calls) == 1
        assert _local_bundle_calls[0]["repository_url"] == "/projects/lib"
        bundle_req = json.loads(_local_bundle_calls[0]["rpc_request_json"])
        bundle_body = (
            bundle_req.get("fetch_local_bundle")
            or bundle_req.get("fetchLocalBundle")
        )
        assert (bundle_body.get("repo_name") or bundle_body.get("repoName")) == "lib"
        analyzing = next(c for c in _update_calls if c["status"] == "analyzing")
        state = json.loads(analyzing["repo_state_json"])
        assert state["lib"] == {"base_commit": "sha-l", "base_branch": "main"}

    async def test_local_repo_bundle_refusal_is_not_blamed_on_the_agent(
        self,
    ) -> None:
        """Council's bundle refusal for one repo names the repo, not the agent."""
        global _dispatch_response_json, _local_bundle_council_error
        _dispatch_response_json = _build_multi_clone_response_json(
            repo_results=[
                {"name": "api", "head_sha": "sha-a", "base_branch_used": "main"},
            ],
        )
        _local_bundle_council_error = (
            "bundle build: the project at /projects/lib is a shallow clone"
        )
        inp = _input(repos=[
            TaskRepoSpec(name="api", provider="gitlab",
                         canonical_url="https://gl/x/api.git",
                         provider_repo_id="1", default_branch="main"),
            TaskRepoSpec(name="lib", provider="local",
                         local_path="/projects/lib", default_branch="main"),
        ])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client, task_queue=QUEUE,
                workflows=[TaskLifecycleWorkflow],
                activities=_LOCAL_ACTIVITIES,
            )
            async with worker:
                out = await env.client.execute_workflow(
                    TaskLifecycleWorkflow.run, inp,
                    id="wf-multi-bundle-refused", task_queue=QUEUE,
                )
        assert out.final_status == "abandoned"
        assert out.error == (
            "repo lib: bundle build: the project at /projects/lib is a shallow clone"
        )

    async def test_repo_error_abandons_task(self) -> None:
        global _dispatch_response_json
        _dispatch_response_json = _build_multi_clone_response_json(
            repo_results=[
                {"name": "api", "head_sha": "", "error": "clone failed"},
            ],
        )
        inp = _input(repos=[
            TaskRepoSpec(name="api", provider="gitlab",
                         canonical_url="https://gl/x/api.git",
                         default_branch="main"),
            TaskRepoSpec(name="web", provider="gitlab",
                         canonical_url="https://gl/x/web.git",
                         default_branch="main"),
        ])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client, task_queue=QUEUE,
                workflows=[TaskLifecycleWorkflow],
                activities=_LOCAL_ACTIVITIES,
            )
            async with worker:
                out = await env.client.execute_workflow(
                    TaskLifecycleWorkflow.run, inp,
                    id="wf-multi-3", task_queue=QUEUE,
                )
        assert out.final_status == "abandoned"
        assert "api" in out.error

    async def test_single_repo_project_keeps_legacy_path(self) -> None:
        inp = _input(repos=[
            TaskRepoSpec(name="api", provider="gitlab",
                         canonical_url="https://gl/x/api.git",
                         default_branch="main"),
        ])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run_until_analyzing(env, inp, workflow_id="wf-multi-4")
        # Legacy single-clone request — no ``repos`` in the envelope.
        req = json.loads(_dispatch_calls[0]["rpc_request_json"])
        body = req.get("clone_repo") or req.get("cloneRepo")
        assert not body.get("repos")
        analyzing = next(c for c in _update_calls if c["status"] == "analyzing")
        assert analyzing.get("repo_state_json", "") == ""


@pytest.mark.asyncio
class TestDeploymentProvisioning:
    """The stand gets its environment right after the clone.

    Without this the worker cannot run the project, and — observed on a live
    task 2026-07-29 — starts simulating a backend rather than admitting it. The
    wiring is easy to break silently, so it is asserted rather than assumed.
    """

    async def test_provisioning_runs_after_clone_with_the_task_identity(
        self,
    ) -> None:
        # ``_reset_state`` is an autouse fixture — it has already run.
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run_until_analyzing(
                env, _input(project_id="proj-9"), workflow_id="wf-provision-1",
            )
        assert len(_provision_calls) == 1
        call = _provision_calls[0]
        assert call["task_id"] == "task-1"
        assert call["project_id"] == "proj-9"
        assert call["vm_id"] == "vm-1"
