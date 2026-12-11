"""Tests for the ``signal_mr_created`` servicer RPC (T8.5).

Signal-only RPC fired by rag-service.``create_mr_for_task`` after a
successful forge ``CreateMR``. Mirrors the test pattern for the other
signal-only RPCs (``answer_permission`` / ``cancel_turn`` / etc.)
established in ``test_task_lifecycle_chat.py``.
"""
from __future__ import annotations

from typing import cast
from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import SignalMrCreatedRequest
from orchestrator_service.servicer import OrchestratorServiceImpl
from orchestrator_service.workflows.task_lifecycle import TaskLifecycleWorkflow
from temporalio.service import RPCError, RPCStatusCode


def _rpc_error(status: RPCStatusCode, message: str = "rpc test") -> RPCError:
    """Construct a real Temporal ``RPCError`` for tests.

    T8.5.followup-c replaced ``type(exc).__name__`` string-matching with
    ``isinstance(exc, RPCError) + status check``, so tests must use real
    RPCError instances (not ``class X(Exception): __name__ = "RPCError"``
    shims like the pre-followup-c code did).
    """
    return RPCError(message, status, raw_grpc_status=b"")


def _make_servicer_with_fake_client() -> tuple[OrchestratorServiceImpl, MagicMock]:
    """Build an ``OrchestratorServiceImpl`` whose Temporal client is a mock.

    Returns the servicer + the fake workflow handle so tests can inspect
    the signal call shape.
    """
    fake_handle = MagicMock()
    fake_handle.signal = AsyncMock()
    fake_client = MagicMock()
    fake_client.get_workflow_handle = MagicMock(return_value=fake_handle)
    servicer = OrchestratorServiceImpl(temporal_client=fake_client)  # type: ignore[arg-type]
    return servicer, fake_handle


@pytest.mark.asyncio
class TestSignalMrCreatedServicer:
    async def test_signals_workflow_with_mr_created(self) -> None:
        servicer, handle = _make_servicer_with_fake_client()
        resp = await servicer.signal_mr_created(
            SignalMrCreatedRequest(task_id="task-1"),
        )
        assert resp.delivered is True
        assert handle.signal.await_count == 1
        # Signal method is the workflow's signal handler — no args.
        (signal_method,) = handle.signal.await_args.args
        assert signal_method is TaskLifecycleWorkflow.mr_created

    async def test_resolves_correct_workflow_id(self) -> None:
        """Workflow id must follow ``task-lifecycle-<task_id>`` so the
        sweep + this RPC reach the same workflow instance."""
        servicer, _handle = _make_servicer_with_fake_client()
        await servicer.signal_mr_created(SignalMrCreatedRequest(task_id="abc-123"))
        # First (and only) positional arg to get_workflow_handle.
        # The fake client is a ``MagicMock`` — cast back so pyright can
        # see ``.call_args`` instead of complaining about MethodType.
        client = cast(MagicMock, servicer._client)  # noqa: SLF001 — test inspects internal
        (workflow_id,) = client.get_workflow_handle.call_args.args
        assert workflow_id == "task-lifecycle-abc-123"

    async def test_empty_task_id_rejected(self) -> None:
        servicer, _handle = _make_servicer_with_fake_client()
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.signal_mr_created(SignalMrCreatedRequest(task_id=""))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "task_id" in (exc_info.value.message or "")

    async def test_workflow_not_found_returns_delivered_false(self) -> None:
        """Terminated workflow surfaces as ``RPCError(NOT_FOUND)`` →
        ``delivered=false`` (NOT a hard failure). The persisted task row
        keeps ``status='submitted'`` and is the source of truth for
        ``task_mr_poll``."""
        servicer, handle = _make_servicer_with_fake_client()
        handle.signal = AsyncMock(side_effect=_rpc_error(
            RPCStatusCode.NOT_FOUND, "workflow gone",
        ))
        resp = await servicer.signal_mr_created(
            SignalMrCreatedRequest(task_id="task-terminated"),
        )
        assert resp.delivered is False

    async def test_rpc_unavailable_propagates_not_silenced(self) -> None:
        """T8.5.followup-c: a Temporal frontend outage (RPCError with
        status != NOT_FOUND) must NOT be silently downgraded to
        ``delivered=false`` — that masks real infrastructure problems
        as workflow termination. The exception bubbles up so the
        api-gateway's circuit breaker + observability catch it."""
        servicer, handle = _make_servicer_with_fake_client()
        handle.signal = AsyncMock(side_effect=_rpc_error(
            RPCStatusCode.UNAVAILABLE, "frontend down",
        ))
        with pytest.raises(RPCError) as exc_info:
            await servicer.signal_mr_created(
                SignalMrCreatedRequest(task_id="task-1"),
            )
        assert exc_info.value.status == RPCStatusCode.UNAVAILABLE

    async def test_unexpected_exception_propagates(self) -> None:
        """A bug-shaped exception (not RPCError / WorkflowNotFoundError)
        propagates so observability catches it — callers can retry."""
        servicer, handle = _make_servicer_with_fake_client()
        handle.signal = AsyncMock(side_effect=RuntimeError("bug"))
        with pytest.raises(RuntimeError, match="bug"):
            await servicer.signal_mr_created(
                SignalMrCreatedRequest(task_id="task-1"),
            )

    async def test_idempotent_repeated_signal(self) -> None:
        """Two consecutive calls both deliver. The workflow's sticky
        ``_mr_created`` flag collapses repeats — no double-advance."""
        servicer, handle = _make_servicer_with_fake_client()
        await servicer.signal_mr_created(SignalMrCreatedRequest(task_id="t"))
        await servicer.signal_mr_created(SignalMrCreatedRequest(task_id="t"))
        assert handle.signal.await_count == 2
