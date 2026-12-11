"""Tests for ``RagServiceImpl.suggest_commit_message_for_task`` (T8.2.b.4.a).

The servicer handler is a one-line bridge between the proto envelope
and the orchestration glue (``suggest_commit_message_for_task`` from
T8.2.b.3.b). Its only real responsibility is **exception → gRPC status
mapping**:

  * ``ValueError`` (empty diff)        → INVALID_ARGUMENT
  * ``GetDiffDispatchError``           → UNAVAILABLE
  * ``CommitMessageDispatchError``     → UNAVAILABLE
  * Anything else                      → INTERNAL

Tests inject the glue callable so we don't reach into agent-gateway /
graph-service / claude-bridge runners.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.rag.v1 import (
    SuggestCommitMessageForTaskRequest,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from rag_service.dispatch_commit_message import CommitMessageDispatchError
from rag_service.dispatch_get_diff import GetDiffDispatchError
from rag_service.servicer import RagServiceImpl

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_servicer(glue: Any) -> RagServiceImpl:
    """Build a RagServiceImpl with the commit-message glue injected.

    ``inner`` and the other handler deps are MagicMocks — not exercised
    by these tests.
    """
    return RagServiceImpl(
        inner=MagicMock(),
        commit_message_glue=glue,
    )


def _request(
    *,
    project_id: str = "proj-1",
    task_id: str = "task-abc",
    vm_id: str = "vm-1",
    provider: str = "claude-code",
    model: str = "sonnet",
    caller_user_id: str = "user-42",
    include_untracked: bool = True,
) -> SuggestCommitMessageForTaskRequest:
    return SuggestCommitMessageForTaskRequest(
        project_id=project_id,
        task_id=task_id,
        vm_id=vm_id,
        provider=provider,
        model=model,
        caller_user_id=caller_user_id,
        include_untracked=include_untracked,
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_commit_message_from_glue() -> None:
    glue = AsyncMock(return_value="feat(workspace): wire bottom bar")
    servicer = _make_servicer(glue)
    out = await servicer.suggest_commit_message_for_task(_request())
    assert out.commit_message == "feat(workspace): wire bottom bar"


@pytest.mark.asyncio
async def test_all_request_fields_threaded_into_glue() -> None:
    captured: dict[str, Any] = {}

    async def _glue(**kwargs: Any) -> str:
        captured.update(kwargs)
        return "MSG"

    servicer = _make_servicer(_glue)
    await servicer.suggest_commit_message_for_task(
        _request(
            project_id="proj-x",
            task_id="task-q",
            vm_id="vm-7",
            provider="codex",
            model="gpt-5",
            caller_user_id="u-1",
            include_untracked=False,
        ),
    )
    assert captured == {
        "project_id": "proj-x",
        "task_id": "task-q",
        "vm_id": "vm-7",
        "provider": "codex",
        "model": "gpt-5",
        "caller_user_id": "u-1",
        "include_untracked": False,
        # Empty proto ``paths`` propagates as an empty tuple — legacy
        # whole-tree behaviour.
        "paths": (),
    }


# ---------------------------------------------------------------------------
# Exception → gRPC status mapping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_value_error_maps_to_invalid_argument() -> None:
    glue = AsyncMock(side_effect=ValueError("diff must be non-empty"))
    servicer = _make_servicer(glue)
    with pytest.raises(GRPCError) as ei:
        await servicer.suggest_commit_message_for_task(_request())
    assert ei.value.status == GRPCStatus.INVALID_ARGUMENT
    # Original message must surface so the api-gateway/UI can render
    # something better than "bad request".
    assert "diff" in (ei.value.message or "")


@pytest.mark.asyncio
async def test_get_diff_dispatch_error_maps_to_unavailable() -> None:
    glue = AsyncMock(
        side_effect=GetDiffDispatchError("agent-gateway dispatch failed (UNAVAILABLE)"),
    )
    servicer = _make_servicer(glue)
    with pytest.raises(GRPCError) as ei:
        await servicer.suggest_commit_message_for_task(_request())
    assert ei.value.status == GRPCStatus.UNAVAILABLE
    assert "agent-gateway" in (ei.value.message or "").lower()


@pytest.mark.asyncio
async def test_commit_dispatch_error_maps_to_unavailable() -> None:
    glue = AsyncMock(
        side_effect=CommitMessageDispatchError("runner crashed mid-turn"),
    )
    servicer = _make_servicer(glue)
    with pytest.raises(GRPCError) as ei:
        await servicer.suggest_commit_message_for_task(_request())
    assert ei.value.status == GRPCStatus.UNAVAILABLE
    assert "runner crashed" in (ei.value.message or "")


@pytest.mark.asyncio
async def test_unexpected_exception_maps_to_internal() -> None:
    """Any non-modelled exception must surface as INTERNAL — never let
    a stray traceback escape as 503/UNAVAILABLE which would mislead the
    operator about what to do."""
    glue = AsyncMock(side_effect=RuntimeError("unexpected"))
    servicer = _make_servicer(glue)
    with pytest.raises(GRPCError) as ei:
        await servicer.suggest_commit_message_for_task(_request())
    assert ei.value.status == GRPCStatus.INTERNAL
    assert "unexpected" in (ei.value.message or "")


# ---------------------------------------------------------------------------
# Default glue
# ---------------------------------------------------------------------------


def test_default_glue_is_real_function() -> None:
    """When ``commit_message_glue`` is not injected, the servicer falls
    back to the real ``suggest_commit_message_for_task`` function."""
    from rag_service.suggest_commit_message_for_task import (
        suggest_commit_message_for_task,
    )

    servicer = RagServiceImpl(inner=MagicMock())
    # Private slot — peeked at intentionally for the wiring contract.
    assert servicer._commit_message_glue is suggest_commit_message_for_task  # noqa: SLF001
