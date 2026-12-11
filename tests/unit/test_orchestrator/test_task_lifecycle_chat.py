"""Tests for workspace chat signals + servicer RPCs (P6.5, T6.10.d).

Two layers:

1. **Workflow signal handlers** — ``submit_user_prompt``, ``cancel_turn``,
   ``answer_permission``, ``answer_question`` dispatch the right
   ``RpcRequest`` oneof to the council-agent via ``dispatch_to_agent``.
   Driven through Temporal's ``WorkflowEnvironment.start_time_skipping``
   with a mocked dispatch activity.
2. **Servicer RPCs** — ``OrchestratorServiceImpl.submit_user_prompt`` etc.
   mint correlation ids and signal the workflow.  Driven directly with
   a fake Temporal client capturing the signal name + args.
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
import orchestrator_service.config
import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AnswerPermissionResponse as AgentAnswerPermissionResponse,
)
from ai_council_proto.ai_council.agent.v1 import (
    AnswerQuestionResponse as AgentAnswerQuestionResponse,
)
from ai_council_proto.ai_council.agent.v1 import (
    CancelTurnResponse as AgentCancelTurnResponse,
)
from ai_council_proto.ai_council.agent.v1 import RpcRequest, RpcResponse
from ai_council_proto.ai_council.agent_gateway.v1 import (
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    AnswerPermissionRequest,
    AnswerQuestionRequest,
    CancelTurnRequest,
    DeliveryOutcome,
    SubmitUserPromptRequest,
)
from orchestrator_service.activities.dispatch_agent import DispatchToAgentResult
from orchestrator_service.activities.provision_deployment import (
    ProvisionDeploymentResult,
)
from orchestrator_service.activities.update_task import UpdateTaskStateResult
from orchestrator_service.servicer import OrchestratorServiceImpl
from orchestrator_service.workflows.task_lifecycle import (
    _MAX_TURN_DEFERRALS,
    _TURN_DEFER_INTERVAL,
    TaskLifecycleInput,
    TaskLifecycleWorkflow,
)
from temporalio import activity
from temporalio.client import WorkflowHandle
from temporalio.service import RPCError, RPCStatusCode
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from tests.unit.grpc_stub_seam import fake_create_stub
from tests.waiting import wait_for_value, wait_until

QUEUE = "test-task-lifecycle-chat"


def _rpc_error(status: RPCStatusCode, message: str = "rpc test") -> RPCError:
    """Construct a real Temporal ``RPCError`` for tests.

    Replaces the older ``class _RPCError(Exception): ...; __name__ =
    "RPCError"`` shim — the servicer's refactor (T8.5.followup-c) now
    uses ``isinstance(exc, RPCError) + status check`` instead of
    matching ``type(exc).__name__``.
    """
    return RPCError(message, status, raw_grpc_status=b"")


# ---------------------------------------------------------------------------
# Activity mocks (mirror test_task_lifecycle_workflow's pattern).
# ---------------------------------------------------------------------------

_dispatch_calls: list[dict[str, Any]] = []
_update_calls: list[dict[str, Any]] = []
# Queued dispatch outcomes: a result to return, or an exception to raise (used
# to exercise the "turn never reached the agent" path).
_dispatch_responses: list[DispatchToAgentResult | BaseException] = []
# Answers for ``interject`` dispatches specifically — see the fake activity.
_interject_responses: list[DispatchToAgentResult] = []
_turn_error_calls: list[dict[str, Any]] = []


def _build_clone_response_json() -> str:
    return json.dumps({
        "request_id": "req-clone",
        "error": "",
        "clone_repo": {
            "stand_path": "/var/lib/council-agent/dev/task-1",
            "head_sha": "abcdef",
        },
    })


# Worker turns whose dispatch must stay IN FLIGHT until the test releases it.
# Keyed by ``request_id`` → event the test sets to let the turn finish.
#
# Needed by the interjection tests, whose whole premise is "the message arrives
# DURING a turn": the workflow only interjects while
# ``_in_flight_prompt_request_id`` is set, and a fake that returns instantly
# leaves no window for the second signal to land in. Without this the tests
# passed or failed on scheduling luck — green in isolation, flaky in a loaded
# full-suite run. Same idiom as ``test_signal_before_active_dropped``'s
# ``clone_release``, applied to a worker turn instead of the clone.
_held_worker_turns: dict[str, asyncio.Event] = {}

# Worker turns whose dispatch has been called and has not returned: the turns the
# fake agent is running. An interjection is answered about THESE (see
# ``mock_dispatch``), the way the real agent answers it about its live runner.
_running_worker_turns: set[str] = set()

# When set, the workflow's write of the worker's session id waits on it. That write
# sits after the turn's dispatch returned and before the workflow clears its
# in-flight turn: the gap in which the agent's turn is over and the workflow does
# not know it yet. Holding it puts a message in that gap on purpose.
_session_write_gate: list[asyncio.Event] = []


def _hold_worker_turn(request_id: str) -> asyncio.Event:
    """Make ``request_id``'s worker-turn dispatch block until the event is set."""
    event = asyncio.Event()
    _held_worker_turns[request_id] = event
    return event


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
    request = _decode_rpc_request_json(rpc_request_json)
    # An interjection races the worker turn it is aimed at, so answering
    # strictly FIFO would hand one's reply to the other depending on scheduling.
    # Answer by op instead — and never with a worker turn's scripted reply: an
    # unscripted interjection is answered the way the agent answers it, delivered
    # while the turn it names is running and not delivered once it has ended.
    # Popping ``_dispatch_responses`` here gave a frame arriving after a turn the
    # NEXT turn's RunPrompt, which then ran on the default reply instead of its own.
    if _is_interject(rpc_request_json):
        if _interject_responses:
            return _interject_responses.pop(0)
        interject = request.interject
        assert interject is not None  # the branch `_is_interject` just read
        return _interject_response(
            delivered_live=interject.prompt_request_id in _running_worker_turns,
        )
    _running_worker_turns.add(request.request_id)
    try:
        held = _held_worker_turns.get(request.request_id)
        if held is not None:
            await held.wait()
        if _dispatch_responses:
            queued = _dispatch_responses.pop(0)
            if isinstance(queued, BaseException):
                raise queued
            return queued
    finally:
        _running_worker_turns.discard(request.request_id)
    # Default success — assume CloneRepo since that's the first call.
    return DispatchToAgentResult(
        rpc_response_json=_build_clone_response_json(), error="",
    )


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
        "task_id": task_id, "status": status,
        "base_commit": base_commit, "stand_path": stand_path,
    })
    return UpdateTaskStateResult(
        task_id=task_id,
        status=status or "created",
        base_commit=base_commit,
        stand_path=stand_path,
    )


_chat_rows: list[dict[str, Any]] = []
_worker_session_calls: list[str] = []


@activity.defn(name="set_task_session_id")
async def mock_set_task_session_id(task_id: str, session_id: str) -> None:
    _ = task_id
    _worker_session_calls.append(session_id)
    for gate in _session_write_gate:
        await gate.wait()


@activity.defn(name="record_turn_error")
async def mock_record_turn_error(
    task_id: str, prompt_request_id: str, code: str, message: str,
) -> bool:
    _turn_error_calls.append({
        "task_id": task_id,
        "prompt_request_id": prompt_request_id,
        "code": code,
        "message": message,
    })
    return True


@activity.defn(name="build_session_recovery_brief")
async def mock_build_session_recovery_brief(task_id: str) -> str:
    """The context a resumed turn falls back on when its session is gone.

    Registered here because the workflow asks for it on every turn that carries
    a session — and an activity the worker does not know about does not fail
    fast: Temporal retries it, and the turn behind it waits out the backoff.
    That is how leaving it unregistered turned two assertions about MESSAGE
    ORDERING into timeouts, with the actual cause four screens down the log.
    """
    return f"[SESSION RECOVERY]\nreconstructed history for {task_id}"


@activity.defn(name="record_user_message")
async def mock_record_user_message(
    task_id: str,
    user_id: str,
    prompt_request_id: str,
    content: str,
    attachments_json: str = "",
) -> bool:
    _chat_rows.append({
        "task_id": task_id,
        "user_id": user_id,
        "prompt_request_id": prompt_request_id,
        "kind": "user_message",
        "content": content,
        "attachments_json": attachments_json,
    })
    return True


# Activities the prompt driver needs, in addition to dispatch+update.
# Deployment provisioning fires right after CloneRepo. These tests exercise the
# chat/turn half of the lifecycle, so the mock just satisfies the worker and
# reports "nothing configured".
@activity.defn(name="provision_task_deployment")
async def mock_provision(
    task_id: str, project_id: str, vm_id: str,
) -> ProvisionDeploymentResult:
    return ProvisionDeploymentResult()


_MENTOR_ACTIVITIES = [
    mock_set_task_session_id,
    mock_record_turn_error,
    mock_record_user_message,
    mock_provision,
    mock_build_session_recovery_brief,
]


def _is_interject(rpc_request_json: str) -> bool:
    request = _decode_rpc_request_json(rpc_request_json)
    return (getattr(request, "_group_current", {}) or {}).get("payload") == "interject"


def _run_prompt_response(*, request_id: str, session_id: str, final_text: str) -> DispatchToAgentResult:
    """A DispatchToAgentResult wrapping a RunPrompt terminal RpcResponse."""
    return DispatchToAgentResult(
        rpc_response_json=json.dumps({
            "request_id": request_id,
            "error": "",
            "run_prompt": {
                "session_id": session_id,
                "total_cost_usd": 0.001,
                "duration_ms": 100,
                "final_text": final_text,
            },
        }),
        error="",
    )


def _deferred_response(*, request_id: str, reason: str) -> DispatchToAgentResult:
    """A turn the agent could not start — no terminal, prompt not consumed."""
    return DispatchToAgentResult(
        rpc_response_json=json.dumps({
            "request_id": request_id,
            "error": "",
            "run_prompt": {"deferred_reason": reason},
        }),
        error="",
    )


def _run_prompt_response_with_undelivered(
    *, request_id: str, undelivered: list[dict[str, str]],
) -> DispatchToAgentResult:
    """A finished turn handing back messages no leg ever read."""
    return DispatchToAgentResult(
        rpc_response_json=json.dumps({
            "request_id": request_id,
            "error": "",
            "run_prompt": {
                "session_id": "ws",
                "duration_ms": 10,
                "final_text": "done",
                "undelivered_messages": undelivered,
            },
        }),
        error="",
    )


def _interject_response(*, delivered_live: bool, queued: bool = False) -> DispatchToAgentResult:
    """A DispatchToAgentResult wrapping an Interject terminal RpcResponse."""
    return DispatchToAgentResult(
        rpc_response_json=json.dumps({
            "request_id": "irrelevant",
            "error": "",
            "interject": {
                "delivered_live": delivered_live,
                "queued_for_next_leg": queued,
            },
        }),
        error="",
    )


@pytest.fixture(autouse=True)
def _reset_state() -> None:
    _dispatch_calls.clear()
    _update_calls.clear()
    _dispatch_responses.clear()
    _interject_responses.clear()
    _chat_rows.clear()
    _worker_session_calls.clear()
    _turn_error_calls.clear()
    _held_worker_turns.clear()
    _running_worker_turns.clear()
    _session_write_gate.clear()


def _input(**overrides: Any) -> TaskLifecycleInput:
    base: dict[str, Any] = {
        "task_id": "task-1",
        "vm_id": "vm-1",
        "canonical_url": "https://github.com/acme/alpha.git",
        "branch": "feat/foo",
    }
    base.update(overrides)
    return TaskLifecycleInput(**base)


async def _wait_until_status(target_status: str) -> None:
    await wait_until(
        lambda: any(c["status"] == target_status for c in _update_calls),
        f"status={target_status} to be persisted "
        f"(saw {[c['status'] for c in _update_calls]})",
    )


async def _wait_for_worker_turns(*ids: str) -> list[str]:
    """Wait until every ``id`` has been dispatched as a worker turn.

    Waiting on a COUNT of dispatches is a race: an interjection and the turn it
    is aimed at are scheduled independently, so the same run can produce them in
    either order and a count reached early reads the list mid-flight. Wait for
    the thing the test is actually about.
    """
    def _worker_ids() -> list[str]:
        seen = [
            _decode_rpc_request_json(d["rpc_request_json"]).request_id
            for d in list(_dispatch_calls)
        ]
        return [w for w in seen if w in ids]

    # `wait_for_value`, not `wait_until` + a second read: callers assert on the EXACT list, a
    # deferred turn is re-offered by design, and two separate readings let that duplicate slip
    # in between the check and the return.
    return await wait_for_value(
        _worker_ids,
        lambda seen: all(i in seen for i in ids),
        f"worker turns {ids} to be dispatched",
    )


async def _wait_for_dispatch_count(count: int) -> None:
    """Wait until the dispatch activity has been called at least ``count`` times."""
    await wait_until(
        lambda: len(_dispatch_calls) >= count,
        f"at least {count} dispatch call(s)",
    )


async def _wait_for_worker_turn_in_flight(request_id: str) -> None:
    """Wait until ``request_id``'s worker turn has actually been dispatched.

    Required before signalling a message that must be treated as an
    INTERJECTION: the workflow only interjects while
    ``_in_flight_prompt_request_id`` is set (``task_lifecycle.submit_user_prompt``),
    so a second signal that arrives before the first turn's dispatch — or after
    it already returned — is correctly handled as a queued turn of its own.
    Signalling without waiting made the interjection tests depend on scheduling
    luck: green in isolation, flaky under a loaded full-suite run.
    """
    await wait_until(
        lambda: request_id in [
            _decode_rpc_request_json(d["rpc_request_json"]).request_id
            for d in list(_dispatch_calls)
        ],
        f"worker turn {request_id} to be dispatched",
    )


async def _start_in_active_state(
    env: WorkflowEnvironment, *, workflow_id: str,
) -> tuple[WorkflowHandle, asyncio.Task[None]]:
    """Drive the workflow through clone → active and return its handle.

    The workflow stays in ``active`` waiting for ``mr_created`` so
    workspace chat signals can be exercised in isolation.  Caller is
    responsible for cancelling ``worker_task`` at teardown.
    """
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[TaskLifecycleWorkflow],
        activities=[mock_dispatch, mock_update, *_MENTOR_ACTIVITIES],
    )
    worker_task = asyncio.create_task(_worker_run(worker))
    handle = await env.client.start_workflow(
        TaskLifecycleWorkflow.run,
        _input(),
        id=workflow_id,
        task_queue=QUEUE,
    )
    # Wait for the workflow to land in ``active``.
    await _wait_until_status("analyzing")
    await _wait_until_status("active")
    return handle, worker_task


def _decode_rpc_request_json(raw_json: str) -> RpcRequest:
    return RpcRequest.from_dict(json.loads(raw_json))


class TestBuildRunPromptRpcRequest:
    """Direct unit for the activity helper (T9.5.b budget threading)."""

    def test_no_dollar_budget_rides_the_run_prompt_request(self) -> None:
        # A task's budget is token caps the gateway checks before it submits; nothing in dollars
        # reaches the agent (owner decision 2026-10-28).
        from orchestrator_service.activities.prompt_dispatch import (
            build_run_prompt_rpc_request,
        )

        raw = build_run_prompt_rpc_request(
            request_id="p1", task_id="task-1", message="hi", session_id="",
            provider="claude-code", model="", attachment_paths=[],
            mcp_config_path="",
        )
        rpc = _decode_rpc_request_json(raw)
        assert rpc.run_prompt is not None
        assert "maxBudgetUsd" not in rpc.run_prompt.to_dict()


# ---------------------------------------------------------------------------
# Workflow signal handlers (P6.5, T6.10.d)
# ---------------------------------------------------------------------------


class TestSubmitUserPromptSignal:
    @pytest.mark.asyncio
    async def test_user_message_runs_single_worker_turn(self) -> None:
        """A user message -> ONE worker turn. Live supervision happens on the
        agent (the mentor gate); the orchestrator no longer runs a turn-based
        mentor cycle."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="t6.10.d-single-turn",
            )
            try:
                _dispatch_responses.append(_run_prompt_response(
                    request_id="prompt-1", session_id="ws", final_text="done",
                ))
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-1", "hello", [], "", "claude-code", "", ""],
                )
                # clone (1) + ONE worker turn (2) -- no mentor dispatches.
                await _wait_for_dispatch_count(2)
                await asyncio.sleep(0.15)  # let any stray dispatch surface
                assert len(_dispatch_calls) == 2
                worker = _decode_rpc_request_json(
                    _dispatch_calls[1]["rpc_request_json"],
                )
                assert worker.request_id == "prompt-1"
                assert worker.run_prompt is not None
                assert worker.run_prompt.message == "hello"  # verbatim
                assert worker.run_prompt.system_prompt_override == ""
                # Worker session persisted authoritatively by the workflow.
                assert _worker_session_calls == ["ws"]
                # The workflow persists exactly the question row; worker turn
                # rows still come from the agent-gateway persister.
                assert [r["kind"] for r in _chat_rows] == ["user_message"]
                assert _chat_rows[0]["prompt_request_id"] == "prompt-1"
                assert _chat_rows[0]["content"] == "hello"
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sent", ["after_the_turn", "in_the_gap"])
    async def test_only_a_resumable_turn_carries_a_recovery_brief(self, sent: str) -> None:
        """The brief rides along when — and only when — a resume can fail.

        A FIRST turn has no session to lose, so building a brief for it would be
        an activity round-trip on the critical path buying nothing. A LATER turn
        carries one, because the agent discovers the session is dead on the VM,
        mid-turn, with no way left to ask Council for anything (ADR-084).

        Pinned here because the wiring is easy to disable without noticing: the
        command is behind `workflow.patched("session-recovery-brief")`, which is
        exactly the sort of guard that silently turns a feature off if its
        condition is ever written the wrong way round.

        ``in_the_gap`` sends the second message after the agent ended the first
        turn and before the workflow noticed: the workflow tries it as an
        interjection, the agent answers that no turn is running, and it becomes
        a turn of its own. Unpinned, a loaded machine chose this timing at random
        and the test read the interjection frame as the second turn.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id=f"t6.10.d-recovery-brief-{sent}",
            )
            try:
                gate = asyncio.Event()
                if sent == "in_the_gap":
                    _session_write_gate.append(gate)
                _dispatch_responses.append(_run_prompt_response(
                    request_id="prompt-1", session_id="ws", final_text="one",
                ))
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-1", "first", [], "", "claude-code", "", ""],
                )
                await _wait_for_dispatch_count(2)
                if sent == "in_the_gap":
                    await wait_until(
                        lambda: _worker_session_calls == ["ws"],
                        "the first turn's session write — the workflow is in the gap",
                    )

                _dispatch_responses.append(_run_prompt_response(
                    request_id="prompt-2", session_id="ws", final_text="two",
                ))
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-2", "continue", [], "", "claude-code", "", ""],
                )
                if sent == "in_the_gap":
                    await wait_until(
                        lambda: any(_is_interject(d["rpc_request_json"]) for d in _dispatch_calls),
                        "the second message tried as an interjection",
                    )
                    gate.set()
                await _wait_for_worker_turns("prompt-1", "prompt-2")

                first, second = (
                    next(
                        request for request in (
                            _decode_rpc_request_json(d["rpc_request_json"])
                            for d in _dispatch_calls
                        )
                        if request.request_id == turn
                    )
                    for turn in ("prompt-1", "prompt-2")
                )
                assert first.run_prompt is not None
                assert second.run_prompt is not None
                assert first.run_prompt.session_recovery_brief == "", (
                    "a first turn has no session to lose and must not pay for a brief"
                )
                assert second.run_prompt.session_id == "ws"
                assert "[SESSION RECOVERY]" in second.run_prompt.session_recovery_brief
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_message_during_a_turn_goes_into_that_turn(self) -> None:
        """The human is watching the worker work and speaking to THAT work.

        This used to queue and start a second turn once the first finished, so
        the correction arrived after the thing it was about was done. It now
        goes to the running turn as an ``interject`` — and NOT as a worker turn
        of its own, which is what the second half of this asserts.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="t6.10.d-submit-queue",
            )
            try:
                _interject_responses.append(_interject_response(
                    delivered_live=True))
                _dispatch_responses.append(_run_prompt_response(
                    request_id="prompt-A", session_id="s", final_text="out-A"))
                # The premise is that B arrives DURING A's turn — so hold A's
                # dispatch open until B has been signalled. Without the hold
                # the fake returns instantly and the test depended on
                # scheduling luck: if A finished first the workflow correctly
                # queues B as a turn of its own and the assertions below fail
                # for a reason that is not the behaviour under test.
                release_a = _hold_worker_turn("prompt-A")
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-A", "first", [], "", "claude-code", "", ""],
                )
                await _wait_for_worker_turn_in_flight("prompt-A")
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-B", "second", [], "", "claude-code", "", ""],
                )
                # clone + worker turn A + the interjection = 3 dispatches.
                await _wait_for_dispatch_count(3)
                release_a.set()
                requests = [
                    _decode_rpc_request_json(d["rpc_request_json"])
                    for d in _dispatch_calls
                ]
                interjections = [
                    r.interject for r in requests
                    if (getattr(r, "_group_current", {}) or {}).get("payload") == "interject"
                ]
                assert len(interjections) == 1
                sent = interjections[0]
                assert sent is not None
                assert sent.content == "second"
                assert sent.prompt_request_id == "prompt-A", (
                    "the human's words must reach the turn in flight"
                )
                worker_ids = [
                    r.request_id for r in requests
                    if r.request_id in ("prompt-A", "prompt-B")
                ]
                assert worker_ids == ["prompt-A"], (
                    "an interjection must not also run as a turn of its own"
                )
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_message_the_turn_could_not_take_still_runs(self) -> None:
        """The turn can end in the gap between the human pressing enter and the
        dispatch landing, and a backend may have no live turn to speak into at
        all. Either way the words must not evaporate — they become a turn."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="t6.10.d-interject-fallback",
            )
            try:
                _interject_responses.append(_interject_response(
                    delivered_live=False))
                _dispatch_responses.append(_run_prompt_response(
                    request_id="prompt-A", session_id="s", final_text="out-A"))
                _dispatch_responses.append(_run_prompt_response(
                    request_id="prompt-B", session_id="s", final_text="out-B"))
                # Same premise as the test above: B must arrive while A's turn
                # is in flight, so that the REFUSED interjection (not a plain
                # between-turns enqueue) is what puts B on the queue.
                release_a = _hold_worker_turn("prompt-A")
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-A", "first", [], "", "claude-code", "", ""],
                )
                await _wait_for_worker_turn_in_flight("prompt-A")
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-B", "second", [], "", "claude-code", "", ""],
                )
                # The interjection must have been attempted and refused before
                # A's turn is allowed to finish — that refusal is what queues B.
                await _wait_for_dispatch_count(3)
                release_a.set()
                # The refused interjection must not swallow the message: both
                # turns run, in order.
                worker_ids = await _wait_for_worker_turns("prompt-A", "prompt-B")

                assert worker_ids == ["prompt-A", "prompt-B"]
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_deferred_turn_is_held_and_run_when_it_can(self) -> None:
        """The agent can answer "not now" — a sign-in card is open in another
        turn and holds the credentials lock. That is not a finished turn, and
        counting it as one ate the user's message (2026-08-18, task 0b5ef2ec).
        The prompt stays queued and is offered again until it can actually run.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="defer-then-run",
            )
            try:
                _dispatch_responses.append(_deferred_response(
                    request_id="prompt-1", reason="sign_in_in_progress"))
                _dispatch_responses.append(_run_prompt_response(
                    request_id="prompt-1", session_id="ws", final_text="done"))
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-1", "hello", [], "", "claude-code", "", ""],
                )
                # clone + the deferred attempt
                await _wait_for_dispatch_count(2)
                # The retry waits on a durable timer; skip to it.
                await env.sleep(_TURN_DEFER_INTERVAL.total_seconds() + 5)
                await _wait_for_dispatch_count(3)

                worker_ids = [
                    _decode_rpc_request_json(d["rpc_request_json"]).request_id
                    for d in _dispatch_calls
                ]
                assert worker_ids.count("prompt-1") == 2, (
                    "the same prompt, offered again — not a new one"
                )
                # And offered with the SAME words. This is the guarantee a
                # person cares about at the sign-in card: they do not retype.
                retry = _decode_rpc_request_json(
                    _dispatch_calls[-1]["rpc_request_json"],
                )
                assert retry.run_prompt is not None
                assert retry.run_prompt.message == "hello"
                assert _turn_error_calls == [], (
                    "nothing failed; it merely waited"
                )
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_turn_deferred_forever_is_reported_not_forgotten(self) -> None:
        """Waiting is bounded. When the sign-in never happens, the person is
        told their message did not run — the alternative is the silence that
        made them wait thirty minutes for nothing."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="defer-until-given-up",
            )
            try:
                for _ in range(_MAX_TURN_DEFERRALS + 1):
                    _dispatch_responses.append(_deferred_response(
                        request_id="prompt-1", reason="sign_in_in_progress"))
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-1", "hello", [], "", "claude-code", "", ""],
                )
                for _ in range(_MAX_TURN_DEFERRALS + 5):
                    if _turn_error_calls:
                        break
                    await env.sleep(_TURN_DEFER_INTERVAL.total_seconds() + 5)

                assert len(_turn_error_calls) == 1
                row = _turn_error_calls[0]
                assert row["prompt_request_id"] == "prompt-1"
                assert row["code"] == "not_run"
                assert "never ran" in row["message"]
                assert "sign-in" in row["message"].lower()
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_message_the_turn_never_read_comes_home_and_runs(self) -> None:
        """The agent can accept a mid-turn message and then end before any leg
        reads it. Its in-memory ledger dies with the turn, so it hands the
        message back — under the chat row that message already owns — and the
        queue's owner runs it."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="undelivered-comes-home",
            )
            try:
                _dispatch_responses.append(_run_prompt_response_with_undelivered(
                    request_id="prompt-A",
                    undelivered=[
                        {"prompt_request_id": "prompt-B", "content": "second"},
                    ],
                ))
                _dispatch_responses.append(_run_prompt_response(
                    request_id="prompt-B", session_id="ws", final_text="out-B"))
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-A", "first", [], "", "claude-code", "", ""],
                )
                worker_ids = await _wait_for_worker_turns("prompt-A", "prompt-B")

                assert worker_ids == ["prompt-A", "prompt-B"]
                returned = _decode_rpc_request_json(
                    _dispatch_calls[-1]["rpc_request_json"],
                )
                assert returned.run_prompt is not None
                assert returned.run_prompt.message == "second", (
                    "run verbatim, under its own id — no second row for it"
                )
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_signal_before_active_dropped(self) -> None:
        """Signal that arrives before the workflow reaches ``active`` is
        a no-op — ``_workspace_active`` flag gates the dispatch.
        """
        # Make the clone dispatch hang so the workflow stays in
        # ``analyzing``.  Pre-signal the handler before the wait.
        async with await WorkflowEnvironment.start_time_skipping() as env:
            clone_release = asyncio.Event()

            @activity.defn(name="dispatch_to_agent")
            async def slow_clone_dispatch(
                vm_id: str, rpc_request_json: str, timeout_seconds: int = 0,
            ) -> DispatchToAgentResult:
                _ = vm_id, timeout_seconds
                _dispatch_calls.append({"rpc_request_json": rpc_request_json})
                await clone_release.wait()
                return DispatchToAgentResult(
                    rpc_response_json=_build_clone_response_json(), error="",
                )

            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[TaskLifecycleWorkflow],
                activities=[
                    slow_clone_dispatch,
                    mock_update,
                    mock_provision,
                    # The pre-active signal still persists its question row.
                    mock_record_user_message,
                ],
            )

            async def _worker_run() -> None:
                with contextlib.suppress(asyncio.CancelledError):
                    await worker.run()

            worker_task = asyncio.create_task(_worker_run())
            try:
                handle = await env.client.start_workflow(
                    TaskLifecycleWorkflow.run,
                    _input(),
                    id="t6.10.d-submit-pre-active",
                    task_queue=QUEUE,
                )
                # Wait until clone dispatch is in flight.
                await _wait_for_dispatch_count(1)

                # Send signal BEFORE clone returns — should be dropped.
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=[
                        "prompt-early", "hi", [],
                        "", "claude-code", "", "",
                    ],
                )
                await asyncio.sleep(0.05)
                # Still only 1 dispatch (clone) — submit was dropped.
                assert len(_dispatch_calls) == 1

                # Release the clone so the workflow doesn't hang the test.
                clone_release.set()
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)


class TestDispatchFailureTerminalizesTheTurn:
    """A turn whose dispatch failed must still END, visibly — and honestly.

    Regression for incident b2d6b03a: ``_dispatch_run_prompt`` logged the
    failure and returned ``("", "")`` — no chat row, no status change. The UI's
    completion oracle is the persisted terminal row, so the user was left
    staring at their own message with no reply and no reason, indefinitely.

    Incident 50952b78 added the honesty half: the old terminal claimed
    "nothing ran … safe to re-send" for turns that had worked for an hour.
    Now only a PROVABLY never-started dispatch (``AgentDispatchNeverStarted``)
    writes ``dispatch_failed``; anything else is ``dispatch_lost`` and must
    tell the reader to check the stand's diff before re-sending.
    """

    @pytest.mark.asyncio
    async def test_a_provably_never_started_dispatch_writes_dispatch_failed(
        self,
    ) -> None:
        from orchestrator_service.activities.dispatch_agent import (
            DISPATCH_NEVER_STARTED_ERROR_TYPE,
        )
        from temporalio.exceptions import ApplicationError

        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="dispatch-failure-terminalizes",
            )
            try:
                # non_retryable delivers the verdict straight to the workflow,
                # which is the state under test here. The retry WINDOW itself
                # (retryable verdicts, ~9 min of waiting) is covered by
                # test_a_restarting_agent_does_not_end_the_work — exercising
                # it end-to-end would make this test wait real backoff time.
                _dispatch_responses.append(
                    ApplicationError(
                        "agent-gateway refused the dispatch before the "
                        "turn could start (request_id=prompt-dead): no "
                        "agent connected for vm_id=vm-1",
                        type=DISPATCH_NEVER_STARTED_ERROR_TYPE,
                        non_retryable=True,
                    ),
                )
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-dead", "hello", [], "", "claude-code", "", ""],
                )
                for _ in range(2000):
                    if _turn_error_calls:
                        break
                    await asyncio.sleep(0.01)

                assert _turn_error_calls, (
                    "a dispatch that never reached the agent must terminalize "
                    "the turn in chat, not fail silently"
                )
                call = _turn_error_calls[0]
                assert call["task_id"] == "task-1"
                # Bound to THIS turn so it renders under the user's message.
                assert call["prompt_request_id"] == "prompt-dead"
                assert call["code"] == "dispatch_failed"
                # The activity's own reason, not Temporal's "Activity task failed".
                assert "no agent connected" in call["message"]
                assert "never started" in call["message"]
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_lost_dispatch_writes_dispatch_lost_not_a_lie(self) -> None:
        """Contact lost mid-dispatch: the turn MAY have run. The terminal must
        not claim "nothing ran, safe to re-send" — the 50952b78 lie — and must
        name the one check that resolves the uncertainty: the stand's diff."""
        from orchestrator_service.activities.dispatch_agent import (
            DISPATCH_LOST_ERROR_TYPE,
        )
        from temporalio.exceptions import ApplicationError

        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="dispatch-lost-terminalizes-honestly",
            )
            try:
                # non_retryable as in the sibling test: the workflow's
                # classification is the state under test, not the retry window.
                _dispatch_responses.append(
                    ApplicationError(
                        "contact with the agent was lost during dispatch; "
                        "it is unknown whether the turn ran "
                        "(request_id=prompt-lost): connection reset",
                        type=DISPATCH_LOST_ERROR_TYPE,
                        non_retryable=True,
                    ),
                )
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-lost", "hello", [], "", "claude-code", "", ""],
                )
                for _ in range(2000):
                    if _turn_error_calls:
                        break
                    await asyncio.sleep(0.01)

                assert _turn_error_calls
                call = _turn_error_calls[0]
                assert call["prompt_request_id"] == "prompt-lost"
                assert call["code"] == "dispatch_lost"
                assert "cannot tell whether it ran" in call["message"]
                assert "diff" in call["message"]
                # The literal cause survives for support.
                assert "connection reset" in call["message"]
                # And the old lie is gone.
                assert "safe to re-send" not in call["message"]
                assert "never started" not in call["message"]
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_gateway_terminal_result_writes_no_workflow_error_row(
        self,
    ) -> None:
        """When the gateway itself terminalized the turn (idle watchdog,
        agent gone), the terminal arrives as a NORMAL result with
        ``error`` set — the gateway already wrote the chat row, so the
        workflow must not double-write one; the driver moves on."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="gateway-terminal-no-double-row",
            )
            try:
                _dispatch_responses.append(
                    DispatchToAgentResult(
                        rpc_response_json=json.dumps({
                            "request_id": "prompt-gw",
                            "error": "The agent was working on this turn but "
                                     "went silent for 3600 seconds",
                            "run_prompt": {},
                        }),
                        error="The agent was working on this turn but went "
                              "silent for 3600 seconds",
                    ),
                )
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-gw", "hello", [], "", "claude-code", "", ""],
                )
                await _wait_for_dispatch_count(2)
                await asyncio.sleep(0.15)
                assert _turn_error_calls == []
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_successful_turn_writes_no_error_row(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="dispatch-success-no-error-row",
            )
            try:
                _dispatch_responses.append(_run_prompt_response(
                    request_id="prompt-ok", session_id="ws", final_text="done",
                ))
                await handle.signal(
                    TaskLifecycleWorkflow.submit_user_prompt,
                    args=["prompt-ok", "hello", [], "", "claude-code", "", ""],
                )
                await _wait_for_dispatch_count(2)
                await asyncio.sleep(0.15)
                assert _turn_error_calls == []
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)


class TestCancelTurnSignal:
    @pytest.mark.asyncio
    async def test_dispatches_cancel_turn_to_agent(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="t6.10.d-cancel-1",
            )
            try:
                # Cancel turn dispatch returns a quick success.
                _dispatch_responses.append(
                    DispatchToAgentResult(
                        rpc_response_json=json.dumps({
                            "request_id": "cancel-1",
                            "error": "",
                            "cancel_turn": {"was_running": True},
                        }),
                        error="",
                    ),
                )
                await handle.signal(
                    TaskLifecycleWorkflow.cancel_turn,
                    args=["prompt-XYZ"],
                )
                await _wait_for_dispatch_count(2)
                rpc = _decode_rpc_request_json(
                    _dispatch_calls[-1]["rpc_request_json"],
                )
                assert rpc.cancel_turn is not None
                assert rpc.cancel_turn.prompt_request_id == "prompt-XYZ"
                # Dispatch's own request_id is fresh (not equal to prompt_request_id).
                assert rpc.request_id != "prompt-XYZ"
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)


class TestAnswerPermissionSignal:
    @pytest.mark.asyncio
    async def test_dispatches_answer_permission_to_agent(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="t6.10.d-perm-1",
            )
            try:
                _dispatch_responses.append(
                    DispatchToAgentResult(
                        rpc_response_json=json.dumps({
                            "request_id": "perm-dispatch-1",
                            "error": "",
                            "answer_permission": {"delivered": True},
                        }),
                        error="",
                    ),
                )
                await handle.signal(
                    TaskLifecycleWorkflow.answer_permission,
                    args=["prompt-XYZ", "perm-42", "allow"],
                )
                await _wait_for_dispatch_count(2)
                rpc = _decode_rpc_request_json(
                    _dispatch_calls[-1]["rpc_request_json"],
                )
                assert rpc.answer_permission is not None
                assert rpc.answer_permission.prompt_request_id == "prompt-XYZ"
                assert rpc.answer_permission.request_id == "perm-42"
                assert rpc.answer_permission.decision == "allow"
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)


class TestAnswerQuestionSignal:
    @pytest.mark.asyncio
    async def test_dispatches_answer_question_to_agent(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="t6.10.d-q-1",
            )
            try:
                _dispatch_responses.append(
                    DispatchToAgentResult(
                        rpc_response_json=json.dumps({
                            "request_id": "q-dispatch-1",
                            "error": "",
                            "answer_question": {"delivered": True},
                        }),
                        error="",
                    ),
                )
                await handle.signal(
                    TaskLifecycleWorkflow.answer_question,
                    args=["prompt-XYZ", "q-7", "user reply"],
                )
                await _wait_for_dispatch_count(2)
                rpc = _decode_rpc_request_json(
                    _dispatch_calls[-1]["rpc_request_json"],
                )
                assert rpc.answer_question is not None
                assert rpc.answer_question.prompt_request_id == "prompt-XYZ"
                assert rpc.answer_question.question_id == "q-7"
                assert rpc.answer_question.answer == "user reply"
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_empty_answer_accepted(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_in_active_state(
                env, workflow_id="t6.10.d-q-empty",
            )
            try:
                _dispatch_responses.append(
                    DispatchToAgentResult(
                        rpc_response_json=json.dumps({
                            "request_id": "q-dispatch-2",
                            "error": "",
                            "answer_question": {"delivered": True},
                        }),
                        error="",
                    ),
                )
                await handle.signal(
                    TaskLifecycleWorkflow.answer_question,
                    args=["prompt-XYZ", "q-7", ""],
                )
                await _wait_for_dispatch_count(2)
                rpc = _decode_rpc_request_json(
                    _dispatch_calls[-1]["rpc_request_json"],
                )
                assert rpc.answer_question is not None
                assert rpc.answer_question.answer == ""
            finally:
                worker_task.cancel()
                await asyncio.gather(worker_task, return_exceptions=True)


# ---------------------------------------------------------------------------
# Servicer RPC layer (P6.5, T6.10.d)
# ---------------------------------------------------------------------------


def _make_servicer_with_fake_client() -> tuple[OrchestratorServiceImpl, MagicMock]:
    """Build an OrchestratorServiceImpl whose Temporal client is a mock.

    The mock returns an async ``signal()`` method we can spy on.  Tests
    don't go through real Temporal — they just verify the servicer
    constructed the right signal name + args + handled the
    workflow-not-found case.
    """
    fake_handle = MagicMock()
    fake_handle.signal = AsyncMock()
    fake_client = MagicMock()
    fake_client.get_workflow_handle = MagicMock(return_value=fake_handle)
    servicer = OrchestratorServiceImpl(temporal_client=fake_client)  # type: ignore[arg-type]
    return servicer, fake_handle


def _patch_state_for_servicer(
    monkeypatch: pytest.MonkeyPatch,
    *,
    session_id: str = "",
    backend_config_json: str = "",
    raise_on_get: BaseException | None = None,
    status: str = "active",
    vm_id: str = "vm-1",
) -> AsyncMock:
    """Patch state-service plumbing for ``submit_user_prompt`` tests.

    The servicer's :func:`_resolve_task_dispatch_fields` opens a fresh
    gRPC channel + stub per call; we redirect both creation hooks at
    a mock so tests stay hermetic (no real network, no Temporal flap).

    Returns the get_task AsyncMock so callers can inspect the call.
    """
    fake_task = MagicMock()
    fake_task.session_id = session_id
    fake_task.backend_config_json = backend_config_json
    # Real strings, not MagicMocks: the control-frame road BRANCHES on these
    # two, and a MagicMock is truthy and matches no status, so a mock would
    # quietly send every test down the happy path.
    fake_task.status = status
    fake_task.vm_id = vm_id
    fake_resp = MagicMock()
    fake_resp.task = fake_task

    fake_stub = MagicMock()
    fake_stub.get_task = AsyncMock(
        return_value=fake_resp, side_effect=raise_on_get,
    )

    fake_channel = MagicMock()
    fake_channel.close = MagicMock()

    monkeypatch.setattr(
        "orchestrator_service.servicer.create_stub",
        fake_create_stub(StateServiceStub=fake_stub, channel=fake_channel),
    )
    return fake_stub.get_task


class _ScriptedAgent:
    """An agent-gateway double that answers one control frame as told.

    The absence of this seam is why the whole class of defect went unseen: the
    old servicer signalled Temporal, so no test could express "the agent replied
    that nobody was listening", and every test asserted the one thing the code
    could always say — ``delivered=True``.
    """

    def __init__(
        self,
        rpc_response: RpcResponse | None = None,
        raises: BaseException | None = None,
    ) -> None:
        self._rpc_response = rpc_response or RpcResponse()
        self._raises = raises
        self.requests: list[DispatchToAgentRequest] = []

    def factory(self) -> _ScriptedAgent:
        return self

    async def dispatch_to_agent(
        self,
        request: DispatchToAgentRequest,
        *,
        timeout: float | None,
    ) -> DispatchToAgentResponse:
        self.requests.append(request)
        if self._raises is not None:
            raise self._raises
        return DispatchToAgentResponse(rpc_response=self._rpc_response)

    @property
    def sent(self) -> RpcRequest:
        """The single RpcRequest that went out — fails loudly if none did."""
        assert len(self.requests) == 1, (
            f"expected exactly one dispatch, got {len(self.requests)}"
        )
        return self.requests[0].rpc_request

    def payload(self, branch: str) -> Any:  # noqa: ANN401 — one of several oneof types
        """The selected oneof member of the single dispatched request.

        Asserting it here rather than at each call site keeps the tests reading
        as statements about behaviour, and makes "the agent got a frame with no
        payload" a named failure instead of an AttributeError on None.
        """
        member = getattr(self.sent, branch, None)
        assert member is not None, f"the dispatched request carried no {branch}"
        return member


def _control_servicer(
    monkeypatch: pytest.MonkeyPatch,
    agent: _ScriptedAgent,
    *,
    status: str = "active",
    vm_id: str = "vm-1",
    raise_on_get: BaseException | None = None,
) -> OrchestratorServiceImpl:
    """Servicer wired to ``agent`` for control frames and to a fake state row."""
    _patch_state_for_servicer(
        monkeypatch, status=status, vm_id=vm_id, raise_on_get=raise_on_get,
    )
    fake_client = MagicMock()
    return OrchestratorServiceImpl(
        temporal_client=fake_client,  # type: ignore[arg-type]
        agent_stub_factory=agent.factory,
    )


@pytest.mark.asyncio
class TestServicerSubmitUserPrompt:
    async def test_signals_workflow_with_minted_prompt_request_id(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, handle = _make_servicer_with_fake_client()
        _patch_state_for_servicer(monkeypatch)
        resp = await servicer.submit_user_prompt(
            SubmitUserPromptRequest(
                task_id="task-1",
                message="hi",
                attachment_paths=[],
            ),
        )
        assert resp.prompt_request_id  # uuid4 hex, non-empty
        assert len(resp.prompt_request_id) == 32  # uuid4 hex length
        assert handle.signal.await_count == 1
        # First positional arg is the workflow signal method.
        # Servicer calls handle.signal(method, args=[...]) — one positional
        # (the signal method) plus the kwarg "args".
        (signal_method,) = handle.signal.await_args.args
        args = handle.signal.await_args.kwargs["args"]
        # Method is the workflow's signal handler.
        assert signal_method is TaskLifecycleWorkflow.submit_user_prompt
        # Args list: [prompt_request_id, message, attachment_paths,
        #             session_id, provider, model, mcp_config_path]
        assert args[0] == resp.prompt_request_id
        assert args[1] == "hi"
        # Without backend_config + session_id, defaults flow through.
        assert args[3] == ""              # session_id
        assert args[4] == "claude-code"   # provider
        assert args[5] == ""              # model
        # mcp_config_path defaults to the VM-side AI Council MCP config so the
        # worker + mentor sessions get the council MCP tools (no backend_config
        # override here).
        assert args[6] == orchestrator_service.config.settings.workspace_mcp_config_path
        assert args[7] == 0.0             # the retired dollar-budget slot

    async def test_the_signal_keeps_its_nine_positions(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The signal's arguments are positional and every running task's history holds signals with
        # nine of them; the eighth (a dollar budget until 2026-10-28) stays as a retired slot, so a
        # recorded signal still hands ``precommit_command`` to the ninth.
        servicer, handle = _make_servicer_with_fake_client()
        _patch_state_for_servicer(monkeypatch)
        await servicer.submit_user_prompt(
            SubmitUserPromptRequest(task_id="task-1", message="hi", attachment_paths=[]),
        )
        args = handle.signal.await_args.kwargs["args"]
        assert len(args) == 9 and args[7] == 0.0
        params = list(inspect.signature(TaskLifecycleWorkflow.submit_user_prompt).parameters)[1:]
        assert len(params) == len(args) and params[8] == "precommit_command"

    async def test_resolves_session_id_from_task_row(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """T6.10.h — session_id read from state-service drives resume."""
        servicer, handle = _make_servicer_with_fake_client()
        get_task = _patch_state_for_servicer(monkeypatch, session_id="sess-abc")
        await servicer.submit_user_prompt(
            SubmitUserPromptRequest(task_id="task-1", message="hi"),
        )
        # state.GetTask called once with the right task_id.
        get_task.assert_awaited_once()
        signal_args = handle.signal.await_args.kwargs["args"]
        assert signal_args[3] == "sess-abc"

    async def test_resolves_backend_config_provider_and_model(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """T6.10.h — provider/model parsed from backend_config_json."""
        servicer, handle = _make_servicer_with_fake_client()
        _patch_state_for_servicer(
            monkeypatch,
            backend_config_json=json.dumps({
                "provider": "codex",
                "model": "gpt-5",
                "mcp_config_path": "/etc/council/mcp.json",
            }),
        )
        await servicer.submit_user_prompt(
            SubmitUserPromptRequest(task_id="task-1", message="hi"),
        )
        signal_args = handle.signal.await_args.kwargs["args"]
        assert signal_args[4] == "codex"
        assert signal_args[5] == "gpt-5"
        assert signal_args[6] == "/etc/council/mcp.json"

    async def test_state_service_failure_falls_back_to_defaults(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """T6.10.h — state flap is best-effort; signal still fires."""
        servicer, handle = _make_servicer_with_fake_client()
        _patch_state_for_servicer(
            monkeypatch,
            raise_on_get=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, "state-service down",
            ),
        )
        resp = await servicer.submit_user_prompt(
            SubmitUserPromptRequest(task_id="task-1", message="hi"),
        )
        assert resp.prompt_request_id  # signal fired, returned id
        signal_args = handle.signal.await_args.kwargs["args"]
        # Defaults applied — no resume, claude-code provider, and the VM-side
        # MCP config still flows so a state flap does not strand the agents
        # without MCP tools.
        assert signal_args[3] == ""
        assert signal_args[4] == "claude-code"
        assert (
            signal_args[6]
            == orchestrator_service.config.settings.workspace_mcp_config_path
        )

    async def test_malformed_backend_config_falls_back_to_defaults(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, handle = _make_servicer_with_fake_client()
        _patch_state_for_servicer(
            monkeypatch,
            backend_config_json="this is not json {",
        )
        await servicer.submit_user_prompt(
            SubmitUserPromptRequest(task_id="task-1", message="hi"),
        )
        signal_args = handle.signal.await_args.kwargs["args"]
        assert signal_args[4] == "claude-code"
        assert signal_args[5] == ""

    async def test_missing_task_id_returns_invalid_argument(self) -> None:
        servicer, _handle = _make_servicer_with_fake_client()
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.submit_user_prompt(
                SubmitUserPromptRequest(task_id="", message="hi"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_message_returns_invalid_argument(self) -> None:
        servicer, _handle = _make_servicer_with_fake_client()
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.submit_user_prompt(
                SubmitUserPromptRequest(task_id="t", message=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_workflow_not_found_translates_to_failed_precondition(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A terminated/non-existent workflow surfaces as RPCError(NOT_FOUND);
        servicer maps to FAILED_PRECONDITION for the api-gateway."""
        servicer, handle = _make_servicer_with_fake_client()
        _patch_state_for_servicer(monkeypatch)
        handle.signal.side_effect = _rpc_error(
            RPCStatusCode.NOT_FOUND, "workflow gone",
        )

        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.submit_user_prompt(
                SubmitUserPromptRequest(task_id="t", message="hi"),
            )
        assert exc_info.value.status == grpclib.const.Status.FAILED_PRECONDITION

    async def test_rpc_unavailable_propagates_not_silenced(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """T8.5.followup-c: a transient Temporal outage (RPCError with
        status != NOT_FOUND) must NOT be silently downgraded to "workflow
        gone" — that masks real infrastructure problems. Such errors
        bubble up so observability catches them."""
        servicer, handle = _make_servicer_with_fake_client()
        _patch_state_for_servicer(monkeypatch)
        handle.signal.side_effect = _rpc_error(
            RPCStatusCode.UNAVAILABLE, "frontend down",
        )

        with pytest.raises(RPCError) as exc_info:
            await servicer.submit_user_prompt(
                SubmitUserPromptRequest(task_id="t", message="hi"),
            )
        assert exc_info.value.status == RPCStatusCode.UNAVAILABLE


@pytest.mark.asyncio
class TestServicerAnswerPermission:
    """The decision reaches the runner, or the caller is told it did not.

    The verdict comes from the AGENT. It used to come from Temporal accepting a
    signal, which is a different question with the same name.
    """

    async def test_delivered_when_the_runner_takes_it(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent = _ScriptedAgent(
            RpcResponse(
                answer_permission=AgentAnswerPermissionResponse(delivered=True),
            ),
        )
        servicer = _control_servicer(monkeypatch, agent)

        resp = await servicer.answer_permission(
            AnswerPermissionRequest(
                task_id="t",
                prompt_request_id="p1",
                request_id="perm-1",
                decision="allow",
            ),
        )

        assert resp.outcome == DeliveryOutcome.DELIVERED
        perm = agent.payload("answer_permission")
        assert perm.prompt_request_id == "p1"
        assert perm.request_id == "perm-1"
        assert perm.decision == "allow"
        sent = agent.sent
        # The frame's own correlation id must differ from the turn's, or
        # agent-gateway's pending-future map collides with the live RunPrompt.
        assert sent.request_id and sent.request_id != "p1"

    async def test_no_listener_when_the_agent_found_no_runner(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent = _ScriptedAgent(
            RpcResponse(
                answer_permission=AgentAnswerPermissionResponse(delivered=False),
            ),
        )
        servicer = _control_servicer(monkeypatch, agent)

        resp = await servicer.answer_permission(
            AnswerPermissionRequest(
                task_id="t",
                prompt_request_id="p",
                request_id="r",
                decision="allow",
            ),
        )

        assert resp.outcome == DeliveryOutcome.NO_LISTENER
        assert resp.detail

    async def test_invalid_decision_rejected(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent = _ScriptedAgent()
        servicer = _control_servicer(monkeypatch, agent)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.answer_permission(
                AnswerPermissionRequest(
                    task_id="t",
                    prompt_request_id="p",
                    request_id="r",
                    decision="maybe",
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert agent.requests == []


@pytest.mark.asyncio
class TestServicerAnswerQuestion:
    async def test_delivered_when_the_runner_takes_it(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent = _ScriptedAgent(
            RpcResponse(
                answer_question=AgentAnswerQuestionResponse(delivered=True),
            ),
        )
        servicer = _control_servicer(monkeypatch, agent)

        resp = await servicer.answer_question(
            AnswerQuestionRequest(
                task_id="t",
                prompt_request_id="p1",
                question_id="q-1",
                answer="reply text",
            ),
        )

        assert resp.outcome == DeliveryOutcome.DELIVERED
        question = agent.payload("answer_question")
        assert question.prompt_request_id == "p1"
        assert question.question_id == "q-1"
        assert question.answer == "reply text"

    async def test_empty_answer_accepted(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent = _ScriptedAgent(
            RpcResponse(
                answer_question=AgentAnswerQuestionResponse(delivered=True),
            ),
        )
        servicer = _control_servicer(monkeypatch, agent)

        resp = await servicer.answer_question(
            AnswerQuestionRequest(
                task_id="t", prompt_request_id="p", question_id="q", answer="",
            ),
        )

        assert resp.outcome == DeliveryOutcome.DELIVERED
        assert agent.payload("answer_question").answer == ""

    async def test_a_dead_runner_is_reported_not_papered_over(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The defect of 2026-08-20, as a test.

        The agent said ``delivered=false`` ("no active runner — late reply
        ignored") and the caller was told the answer had landed. Everything
        downstream — the green card, the turn that never resumed — followed
        from this one sentence being lost.
        """
        agent = _ScriptedAgent(
            RpcResponse(
                answer_question=AgentAnswerQuestionResponse(delivered=False),
            ),
        )
        servicer = _control_servicer(monkeypatch, agent)

        resp = await servicer.answer_question(
            AnswerQuestionRequest(
                task_id="t", prompt_request_id="p", question_id="q", answer="ok",
            ),
        )

        assert resp.outcome == DeliveryOutcome.NO_LISTENER
        assert resp.detail

    async def test_an_unreachable_agent_is_not_read_as_no_listener(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Losing contact is not proof the runner died.

        agent-gateway refuses with FAILED_PRECONDITION while an agent is
        restarting, and a restarting agent REATTACHES to its in-flight turns.
        Calling that NO_LISTENER would let the caller start a second worker in
        the same stand.
        """
        agent = _ScriptedAgent(
            raises=grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "no agent connected for vm_id=vm-1",
            ),
        )
        servicer = _control_servicer(monkeypatch, agent)

        resp = await servicer.answer_question(
            AnswerQuestionRequest(
                task_id="t", prompt_request_id="p", question_id="q", answer="ok",
            ),
        )

        assert resp.outcome == DeliveryOutcome.UNREACHABLE
        assert "no agent connected" in resp.detail

    async def test_an_agent_side_error_is_unreachable_not_no_listener(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``runner.answer_question raised`` means a runner EXISTS."""
        agent = _ScriptedAgent(
            RpcResponse(error="runner.answer_question raised: RuntimeError: x"),
        )
        servicer = _control_servicer(monkeypatch, agent)

        resp = await servicer.answer_question(
            AnswerQuestionRequest(
                task_id="t", prompt_request_id="p", question_id="q", answer="ok",
            ),
        )

        assert resp.outcome == DeliveryOutcome.UNREACHABLE

    async def test_a_reply_on_the_wrong_branch_does_not_explode(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """betterproto RAISES on a non-selected oneof member.

        An older agent build answering under a different branch must degrade to
        an honest "could not tell", not take the RPC down with an exception.
        """
        agent = _ScriptedAgent(
            RpcResponse(cancel_turn=AgentCancelTurnResponse(was_running=True)),
        )
        servicer = _control_servicer(monkeypatch, agent)

        resp = await servicer.answer_question(
            AnswerQuestionRequest(
                task_id="t", prompt_request_id="p", question_id="q", answer="ok",
            ),
        )

        assert resp.outcome == DeliveryOutcome.UNREACHABLE

    async def test_a_terminal_task_is_task_gone_and_dispatches_nothing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent = _ScriptedAgent()
        servicer = _control_servicer(monkeypatch, agent, status="archived")

        resp = await servicer.answer_question(
            AnswerQuestionRequest(
                task_id="t", prompt_request_id="p", question_id="q", answer="ok",
            ),
        )

        assert resp.outcome == DeliveryOutcome.TASK_GONE
        assert agent.requests == []

    async def test_a_task_without_a_vm_is_task_gone(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent = _ScriptedAgent()
        servicer = _control_servicer(monkeypatch, agent, vm_id="")

        resp = await servicer.answer_question(
            AnswerQuestionRequest(
                task_id="t", prompt_request_id="p", question_id="q", answer="ok",
            ),
        )

        assert resp.outcome == DeliveryOutcome.TASK_GONE
        assert agent.requests == []

    async def test_an_unreadable_task_row_asks_the_agent_rather_than_guessing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A state-service blip must not be reported as "the task is gone".

        It is not known whether a runner is waiting, and UNKNOWN is the honest
        answer — TASK_GONE would seal a live card.
        """
        agent = _ScriptedAgent()
        servicer = _control_servicer(
            monkeypatch,
            agent,
            raise_on_get=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, "state-service down",
            ),
        )

        resp = await servicer.answer_question(
            AnswerQuestionRequest(
                task_id="t", prompt_request_id="p", question_id="q", answer="ok",
            ),
        )

        assert resp.outcome == DeliveryOutcome.UNREACHABLE
        assert agent.requests == []


@pytest.mark.asyncio
class TestServicerCancelTurn:
    async def test_delivered_when_a_runner_was_cancelled(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent = _ScriptedAgent(
            RpcResponse(cancel_turn=AgentCancelTurnResponse(was_running=True)),
        )
        servicer = _control_servicer(monkeypatch, agent)

        resp = await servicer.cancel_turn(
            CancelTurnRequest(task_id="t", prompt_request_id="prompt-XYZ"),
        )

        assert resp.outcome == DeliveryOutcome.DELIVERED
        assert agent.payload("cancel_turn").prompt_request_id == "prompt-XYZ"

    async def test_cancel_reads_was_running_not_delivered(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """CancelTurn's verdict field has a different NAME from the answers'.

        Reading ``delivered`` off this branch yields ``False`` for every cancel
        — silently, because a missing attribute looks exactly like a false one.
        """
        agent = _ScriptedAgent(
            RpcResponse(cancel_turn=AgentCancelTurnResponse(was_running=False)),
        )
        servicer = _control_servicer(monkeypatch, agent)

        resp = await servicer.cancel_turn(
            CancelTurnRequest(task_id="t", prompt_request_id="p"),
        )

        assert resp.outcome == DeliveryOutcome.NO_LISTENER

    async def test_missing_prompt_request_id_rejected(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent = _ScriptedAgent()
        servicer = _control_servicer(monkeypatch, agent)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.cancel_turn(
                CancelTurnRequest(task_id="t", prompt_request_id=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert agent.requests == []
