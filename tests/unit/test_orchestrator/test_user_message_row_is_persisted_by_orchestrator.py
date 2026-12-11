"""The user's question must land in the chat transcript on EVERY submit path.

Observed live 2026-08-06: a prompt submitted straight to the orchestrator
produced a chat full of worker events and NO question row — the row was owned
by the two api-gateway submit handlers (WS + REST) and by nothing else, so any
path that bypassed them wrote nothing. The fix moves ownership to the single
choke point every path funnels through: ``submit_user_prompt`` persists the
row itself.

Two shapes follow from that choice and are asserted here:

* the row is written BEFORE the drop branches — a signal that is dropped for
  processing (pre-clone, or redelivered) still keeps its question in history,
  exactly as when the gateway wrote unconditionally;
* the write sits behind an ADR-047 ``workflow.patched`` gate (shape asserted in
  ``test_signal_command_changes_are_gated``), because every live history has
  the signal with no activity after it.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import RpcRequest
from orchestrator_service.activities.dispatch_agent import DispatchToAgentResult
from orchestrator_service.activities.provision_deployment import (
    ProvisionDeploymentResult,
)
from orchestrator_service.activities.update_task import UpdateTaskStateResult
from orchestrator_service.workflows.task_lifecycle import (
    TaskLifecycleInput,
    TaskLifecycleWorkflow,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from tests.waiting import wait_until

QUEUE = "test-user-message-row-persist"

_dispatch_calls: list[dict[str, Any]] = []
_update_calls: list[dict[str, Any]] = []
_user_message_rows: list[dict[str, Any]] = []
_persist_exc: BaseException | None = None

# Held closed to park the workflow where the test needs it: clone gate closed
# keeps it pre-active; turn gate closed keeps a worker turn in flight. Fresh
# events per test — an asyncio.Event binds to the loop that first awaits it,
# and every test runs its own loop.
_gates: dict[str, asyncio.Event] = {}


def _op_of(rpc_request_json: str) -> str:
    request = RpcRequest.from_dict(json.loads(rpc_request_json))
    return (getattr(request, "_group_current", {}) or {}).get("payload", "")


@activity.defn(name="dispatch_to_agent")
async def mock_dispatch(
    vm_id: str,
    rpc_request_json: str,
    timeout_seconds: int = 0,
) -> DispatchToAgentResult:
    _ = vm_id, timeout_seconds
    _dispatch_calls.append({"rpc_request_json": rpc_request_json})
    op = _op_of(rpc_request_json)
    if op == "clone_repo":
        await _gates["clone"].wait()
        return DispatchToAgentResult(
            rpc_response_json=json.dumps({
                "request_id": "req-clone",
                "error": "",
                "clone_repo": {
                    "stand_path": "/var/lib/council-agent/dev/task-1",
                    "head_sha": "abcdef",
                },
            }),
            error="",
        )
    if op == "interject":
        return DispatchToAgentResult(
            rpc_response_json=json.dumps({
                "request_id": "irrelevant",
                "error": "",
                "interject": {"delivered_live": True, "queued_for_next_leg": False},
            }),
            error="",
        )
    if op == "run_prompt":
        await _gates["turn"].wait()
        request = RpcRequest.from_dict(json.loads(rpc_request_json))
        return DispatchToAgentResult(
            rpc_response_json=json.dumps({
                "request_id": request.request_id,
                "error": "",
                "run_prompt": {
                    "session_id": "ws",
                    "total_cost_usd": 0.0,
                    "duration_ms": 1,
                    "final_text": "done",
                },
            }),
            error="",
        )
    return DispatchToAgentResult(rpc_response_json="{}", error="")


@activity.defn(name="update_task_state")
async def mock_update(
    task_id: str,
    status: str = "",
    base_commit: str = "",
    stand_path: str = "",
    error_message: str = "",
    repo_state_json: str = "",
) -> UpdateTaskStateResult:
    _update_calls.append({"task_id": task_id, "status": status})
    return UpdateTaskStateResult(
        task_id=task_id,
        status=status or "created",
        base_commit=base_commit,
        stand_path=stand_path,
    )


@activity.defn(name="provision_task_deployment")
async def mock_provision(
    task_id: str, project_id: str, vm_id: str,
) -> ProvisionDeploymentResult:
    return ProvisionDeploymentResult()


@activity.defn(name="set_task_session_id")
async def mock_set_task_session_id(task_id: str, session_id: str) -> None:
    pass


@activity.defn(name="record_turn_error")
async def mock_record_turn_error(
    task_id: str, prompt_request_id: str, code: str, message: str,
) -> bool:
    return True


@activity.defn(name="record_user_message")
async def mock_record_user_message(
    task_id: str,
    user_id: str,
    prompt_request_id: str,
    content: str,
    attachments_json: str = "",
) -> bool:
    if _persist_exc is not None:
        raise _persist_exc
    _user_message_rows.append({
        "task_id": task_id,
        "user_id": user_id,
        "prompt_request_id": prompt_request_id,
        "content": content,
        "attachments_json": attachments_json,
    })
    return True


_ACTIVITIES = [
    mock_dispatch,
    mock_update,
    mock_provision,
    mock_set_task_session_id,
    mock_record_turn_error,
    mock_record_user_message,
]


@pytest.fixture(autouse=True)
async def _reset_state() -> None:
    _dispatch_calls.clear()
    _update_calls.clear()
    _user_message_rows.clear()
    _gates["clone"] = asyncio.Event()
    _gates["turn"] = asyncio.Event()

    global _persist_exc
    _persist_exc = None


#: Kept as a name so the call sites read unchanged; the patience lives in `_waiting`, which
#: measures it in SECONDS rather than in polls. Five copies of this loop existed, each
#: spelling "wait two seconds" in a way that meant it only on an idle machine.
_wait_until = wait_until


async def _start(env: WorkflowEnvironment, workflow_id: str) -> tuple[Any, asyncio.Task[None]]:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[TaskLifecycleWorkflow],
        activities=_ACTIVITIES,
    )
    worker_task = asyncio.create_task(_worker_run(worker))
    handle = await env.client.start_workflow(
        TaskLifecycleWorkflow.run,
        TaskLifecycleInput(
            task_id="task-1",
            vm_id="vm-1",
            canonical_url="https://github.com/acme/alpha.git",
            branch="feat/foo",
            user_id="user-1",
        ),
        id=workflow_id,
        task_queue=QUEUE,
    )
    return handle, worker_task


async def _wait_active() -> None:
    await _wait_until(
        lambda: any(c["status"] == "active" for c in _update_calls),
        "workflow to reach active",
    )


def _signal_args(prid: str, message: str, attachments: list[str] | None = None) -> list[Any]:
    return [prid, message, attachments or [], "", "claude-code", "", ""]


def _worker_turn_ids() -> list[str]:
    return [
        _dispatch_request_id(d["rpc_request_json"])
        for d in _dispatch_calls
        if _op_of(d["rpc_request_json"]) == "run_prompt"
    ]


def _dispatch_request_id(rpc_request_json: str) -> str:
    return RpcRequest.from_dict(json.loads(rpc_request_json)).request_id


class TestTheQuestionRowIsPersisted:
    @pytest.mark.asyncio
    async def test_an_active_submit_persists_the_question_row(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env, "persist-active")
            try:
                _gates["clone"].set()
                await _wait_active()

                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=_signal_args("p-1", "fix the login bug", ["/x.txt"]),
                )
                await _wait_until(
                    lambda: len(_user_message_rows) == 1, "the question row",
                )
                row = _user_message_rows[0]
                assert row == {
                    "task_id": "task-1",
                    "user_id": "user-1",
                    "prompt_request_id": "p-1",
                    "content": "fix the login bug",
                    "attachments_json": '["/x.txt"]',
                }
                # The turn still runs — persisting is not a substitute for
                # processing.
                await _wait_until(lambda: "p-1" in _worker_turn_ids(), "the turn")
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_dropped_signal_still_gets_its_row(self) -> None:
        """A signal that lands pre-clone is dropped for PROCESSING — but its
        question lands in history, as it did when the gateway wrote the row
        unconditionally."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env, "persist-pre-active")
            try:
                await _wait_until(
                    lambda: any(
                        _op_of(d["rpc_request_json"]) == "clone_repo"
                        for d in _dispatch_calls
                    ),
                    "the clone dispatch to be in flight",
                )
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=_signal_args("p-early", "are you there?"),
                )
                await _wait_until(
                    lambda: len(_user_message_rows) == 1,
                    "the question row of a dropped signal",
                )
                assert _user_message_rows[0]["prompt_request_id"] == "p-early"

                # Dropped for processing stays dropped: releasing the clone
                # must not turn the early message into a worker turn.
                _gates["clone"].set()
                await _wait_active()
                await asyncio.sleep(0.15)
                assert _worker_turn_ids() == []
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_redelivered_signal_persists_one_row(self) -> None:
        """Temporal signals are at-least-once; the seen-id set must keep the
        row single too, not only the queue."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env, "persist-once")
            try:
                _gates["clone"].set()
                await _wait_active()

                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=_signal_args("p-dup", "hello"),
                )
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=_signal_args("p-dup", "hello"),
                )
                await _wait_until(lambda: "p-dup" in _worker_turn_ids(), "the turn")
                await asyncio.sleep(0.15)
                assert [r["prompt_request_id"] for r in _user_message_rows] == [
                    "p-dup",
                ]
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_an_interjection_gets_its_own_row(self) -> None:
        """The mid-turn voice is a user message like any other — the transcript
        must show what the human said into the running turn."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env, "persist-interject")
            try:
                _gates["clone"].set()
                await _wait_active()

                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=_signal_args("p-a", "first"),
                )
                await _wait_until(lambda: "p-a" in _worker_turn_ids(), "turn A")

                # Turn A is in flight (turn gate closed): the second message is
                # an interjection, not a queued turn.
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=_signal_args("p-b", "wait, actually look at X"),
                )
                await _wait_until(
                    lambda: len(_user_message_rows) == 2, "both question rows",
                )
                assert [r["prompt_request_id"] for r in _user_message_rows] == [
                    "p-a", "p-b",
                ]
                assert [r["content"] for r in _user_message_rows] == [
                    "first", "wait, actually look at X",
                ]
                await asyncio.sleep(0.15)
                assert "p-b" not in _worker_turn_ids(), (
                    "an interjection must not also run as a turn of its own"
                )
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_persist_failure_does_not_stop_the_turn(self) -> None:
        """History is best-effort: state-service being down must not eat the
        user's message — the turn still runs, as the gateway's swallowed
        persist failure did."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env, "persist-failure")
            try:
                _gates["clone"].set()
                await _wait_active()

                # Non-retryable: a terminal persist failure must surface to the
                # workflow's best-effort catch on the FIRST attempt. A retryable
                # error would sit in _UPDATE_RETRY's backoff (~7s) before the
                # catch engages — retry semantics are Temporal's own business,
                # not what this test verifies.
                global _persist_exc
                _persist_exc = ApplicationError(
                    "state-service down", non_retryable=True,
                )
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=_signal_args("p-x", "despite everything"),
                )
                await _wait_until(lambda: "p-x" in _worker_turn_ids(), "the turn")
                assert _user_message_rows == []
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)
