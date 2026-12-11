"""Tests for ``RagServiceImpl.commit_for_task`` (T8.2.d.1.b.2).

Mirror of ``test_servicer_suggest_commit_message.py``. The handler is
a one-line bridge between the proto envelope and the
``dispatch_commit`` helper (T8.2.d.1.b.1). Its only real
responsibility is **exception → gRPC status mapping** keyed off the
canonical phrases established in ``council_agent.handlers.commit``:

  * ``CommitDispatchError`` containing ``"nothing to commit"`` → INVALID_ARGUMENT
  * Other ``CommitDispatchError``                              → UNAVAILABLE
  * Anything else                                              → INTERNAL
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.rag.v1 import (
    CommitForTaskRequest,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from rag_service.dispatch_commit import CommitDispatchError, CommitResult
from rag_service.servicer import RagServiceImpl

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_servicer(dispatcher: Any) -> RagServiceImpl:
    """Build a RagServiceImpl with the commit dispatcher injected."""
    return RagServiceImpl(
        inner=MagicMock(),
        commit_dispatcher=dispatcher,
    )


def _request(
    *,
    project_id: str = "proj-1",
    task_id: str = "task-abc",
    vm_id: str = "vm-1",
    message: str = "feat(workspace): wire commit",
    staged_paths: list[str] | None = None,
) -> CommitForTaskRequest:
    return CommitForTaskRequest(
        project_id=project_id,
        task_id=task_id,
        vm_id=vm_id,
        message=message,
        staged_paths=list(staged_paths or []),
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_commit_metadata_from_dispatcher() -> None:
    dispatcher = AsyncMock(
        return_value=CommitResult(
            sha="abcdef0123456789abcdef0123456789abcdef01",
            subject="feat(workspace): wire commit",
            signed=True,
        ),
    )
    servicer = _make_servicer(dispatcher)
    out = await servicer.commit_for_task(_request())
    assert out.commit_sha == "abcdef0123456789abcdef0123456789abcdef01"
    assert out.commit_subject == "feat(workspace): wire commit"
    assert out.signed is True


@pytest.mark.asyncio
async def test_staged_paths_threaded_into_dispatcher() -> None:
    """Per-file staging — when the operator picks files in the FileTree,
    the chosen paths must reach the agent's commit handler verbatim so
    `git add -- <paths>` stages exactly that subset."""
    captured: dict[str, Any] = {}

    async def _dispatch(**kwargs: Any) -> CommitResult:
        captured.update(kwargs)
        return CommitResult(sha="0" * 40, subject="x", signed=False)

    servicer = _make_servicer(_dispatch)
    await servicer.commit_for_task(
        _request(staged_paths=["src/a.py", "tests/test_a.py"]),
    )
    assert captured["staged_paths"] == ["src/a.py", "tests/test_a.py"]


@pytest.mark.asyncio
async def test_all_request_fields_threaded_into_dispatcher() -> None:
    captured: dict[str, Any] = {}

    async def _dispatch(**kwargs: Any) -> CommitResult:
        captured.update(kwargs)
        return CommitResult(sha="0" * 40, subject="x", signed=False)

    servicer = _make_servicer(_dispatch)
    await servicer.commit_for_task(
        _request(
            project_id="proj-x",
            task_id="task-q",
            vm_id="vm-7",
            message="feat: bundle\n\nbody",
        ),
    )
    assert captured == {
        "vm_id": "vm-7",
        "task_id": "task-q",
        "message": "feat: bundle\n\nbody",
        # `staged_paths` is always passed (even when empty) so the
        # dispatcher signature is total — empty list = "stage
        # everything", the agent falls back to ``git add -A``.
        "staged_paths": [],
    }
    # project_id is NOT forwarded to the dispatcher (commit is VM-local
    # once dispatched; project_id rides for observability only).


# ---------------------------------------------------------------------------
# Status mapping (canonical-phrase substring matching)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_nothing_to_commit_maps_to_invalid_argument() -> None:
    """Canonical phrase from `council_agent.handlers.commit` —
    «nothing to commit (working tree clean): …». api-gateway → 400."""
    dispatcher = AsyncMock(
        side_effect=CommitDispatchError(
            "nothing to commit (working tree clean): nothing added to commit but untracked files present",
        ),
    )
    servicer = _make_servicer(dispatcher)
    with pytest.raises(GRPCError) as ei:
        await servicer.commit_for_task(_request())
    assert ei.value.status == GRPCStatus.INVALID_ARGUMENT
    assert "nothing to commit" in (ei.value.message or "")


@pytest.mark.asyncio
async def test_generic_dispatch_error_maps_to_unavailable() -> None:
    """Any other CommitDispatchError (transport, generic git failure,
    GPG signing failure) → UNAVAILABLE. api-gateway → 503."""
    dispatcher = AsyncMock(
        side_effect=CommitDispatchError(
            "agent-gateway dispatch failed (UNAVAILABLE): connection refused",
        ),
    )
    servicer = _make_servicer(dispatcher)
    with pytest.raises(GRPCError) as ei:
        await servicer.commit_for_task(_request())
    assert ei.value.status == GRPCStatus.UNAVAILABLE
    assert "agent-gateway" in (ei.value.message or "").lower()


@pytest.mark.asyncio
async def test_git_commit_failure_maps_to_unavailable() -> None:
    """Generic `git commit failed (exit N)` from the agent → UNAVAILABLE."""
    dispatcher = AsyncMock(
        side_effect=CommitDispatchError(
            "git commit failed (exit 1): hook aborted commit",
        ),
    )
    servicer = _make_servicer(dispatcher)
    with pytest.raises(GRPCError) as ei:
        await servicer.commit_for_task(_request())
    assert ei.value.status == GRPCStatus.UNAVAILABLE


@pytest.mark.asyncio
async def test_gpg_signing_failure_maps_to_unavailable() -> None:
    """Signing failure (key missing from keyring) is also UNAVAILABLE
    — the operator fixes it on the VM, not in the request."""
    dispatcher = AsyncMock(
        side_effect=CommitDispatchError(
            "git commit failed (exit 128): gpg: signing failed: no secret key",
        ),
    )
    servicer = _make_servicer(dispatcher)
    with pytest.raises(GRPCError) as ei:
        await servicer.commit_for_task(_request())
    assert ei.value.status == GRPCStatus.UNAVAILABLE
    assert "gpg" in (ei.value.message or "").lower()


@pytest.mark.asyncio
async def test_unexpected_exception_maps_to_internal() -> None:
    dispatcher = AsyncMock(side_effect=RuntimeError("unexpected"))
    servicer = _make_servicer(dispatcher)
    with pytest.raises(GRPCError) as ei:
        await servicer.commit_for_task(_request())
    assert ei.value.status == GRPCStatus.INTERNAL
    assert "unexpected" in (ei.value.message or "")


# ---------------------------------------------------------------------------
# Default dispatcher injection
# ---------------------------------------------------------------------------


def test_default_dispatcher_is_real_function() -> None:
    """When ``commit_dispatcher`` is not injected, the servicer falls
    back to the real ``dispatch_commit`` function from T8.2.d.1.b.1."""
    from rag_service.dispatch_commit import dispatch_commit

    servicer = RagServiceImpl(inner=MagicMock())
    # Private slot — peeked at intentionally for the wiring contract.
    assert servicer._commit_dispatcher is dispatch_commit  # noqa: SLF001
