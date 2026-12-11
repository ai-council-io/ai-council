"""Tests for the rag-service commit-message orchestration glue (T8.2.b.3.b).

Pulls together the three Council-side helpers that were built in
isolation (b.1 prompt assembler, b.2 SuggestCommitMessage dispatcher,
b.3.a GetDiff dispatcher) into a single async function the api-gateway
can call.

The glue itself owns no domain logic — its only contract is
**orchestration order** (diff first, prompt second, dispatch third)
plus **exception propagation** (each helper's exception type passes
through unchanged so the api-gateway can map distinct categories to
distinct HTTP statuses):

  * GetDiffDispatchError    → 502/503 (agent / transport)
  * ValueError              → 400  (no working-tree changes)
  * CommitMessageDispatchError → 502/503 (agent / transport)
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from rag_service.dispatch_commit_message import CommitMessageDispatchError
from rag_service.dispatch_get_diff import GetDiffDispatchError
from rag_service.suggest_commit_message_for_task import (
    suggest_commit_message_for_task,
)

# ---------------------------------------------------------------------------
# Defaults / helpers
# ---------------------------------------------------------------------------


def _ok_get_diff(diff: str = "diff --git a/foo b/foo\n@@ -1 +1 @@\n-1\n+2\n") -> AsyncMock:
    """AsyncMock returning a non-empty diff blob."""
    return AsyncMock(return_value=diff)


def _ok_assemble(prompt: str = "PROMPT BODY") -> AsyncMock:
    """AsyncMock returning a finished prompt string."""
    return AsyncMock(return_value=prompt)


def _ok_dispatch(message: str = "feat(x): glue ok") -> AsyncMock:
    """AsyncMock returning a finished commit-message string."""
    return AsyncMock(return_value=message)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_dispatched_commit_message() -> None:
    out = await suggest_commit_message_for_task(
        vm_id="vm-1",
        task_id="task-abc",
        project_id="proj-1",
        provider="claude-code",
        model="sonnet",
        get_diff=_ok_get_diff(),
        assemble_prompt=_ok_assemble(),
        dispatch=_ok_dispatch("feat(workspace): glue ok"),
    )
    assert out == "feat(workspace): glue ok"


@pytest.mark.asyncio
async def test_calls_helpers_in_order_diff_then_prompt_then_dispatch() -> None:
    """Order matters: diff feeds the prompt, prompt feeds the dispatch.
    A subtle bug would be to await dispatch before the prompt resolves —
    we lock the order with sequential awaits and check it."""
    call_order: list[str] = []

    async def _get_diff(**_: Any) -> str:
        call_order.append("get_diff")
        return "DIFF"

    async def _assemble(**_: Any) -> str:
        call_order.append("assemble")
        return "PROMPT"

    async def _dispatch(**_: Any) -> str:
        call_order.append("dispatch")
        return "MSG"

    out = await suggest_commit_message_for_task(
        vm_id="vm-1", task_id="t", project_id="p",
        provider="claude-code", model="sonnet",
        get_diff=_get_diff, assemble_prompt=_assemble, dispatch=_dispatch,
    )
    assert out == "MSG"
    assert call_order == ["get_diff", "assemble", "dispatch"]


@pytest.mark.asyncio
async def test_diff_blob_threaded_into_assembler() -> None:
    captured: dict[str, Any] = {}

    async def _assemble(**kwargs: Any) -> str:
        captured.update(kwargs)
        return "PROMPT"

    await suggest_commit_message_for_task(
        vm_id="vm-1", task_id="t", project_id="proj-x",
        provider="claude-code", model="sonnet", caller_user_id="user-42",
        get_diff=_ok_get_diff("THE DIFF"),
        assemble_prompt=_assemble,
        dispatch=_ok_dispatch(),
    )
    assert captured["project_id"] == "proj-x"
    assert captured["diff"] == "THE DIFF"
    assert captured["caller_user_id"] == "user-42"


@pytest.mark.asyncio
async def test_assembled_prompt_threaded_into_dispatcher() -> None:
    captured: dict[str, Any] = {}

    async def _dispatch(**kwargs: Any) -> str:
        captured.update(kwargs)
        return "MSG"

    await suggest_commit_message_for_task(
        vm_id="vm-7", task_id="task-q",
        project_id="p", provider="codex", model="gpt-5",
        get_diff=_ok_get_diff(), assemble_prompt=_ok_assemble("THE PROMPT"),
        dispatch=_dispatch,
    )
    assert captured["vm_id"] == "vm-7"
    assert captured["task_id"] == "task-q"
    assert captured["prompt"] == "THE PROMPT"
    assert captured["provider"] == "codex"
    assert captured["model"] == "gpt-5"


@pytest.mark.asyncio
async def test_include_untracked_passes_through_to_get_diff() -> None:
    captured: dict[str, Any] = {}

    async def _get_diff(**kwargs: Any) -> str:
        captured.update(kwargs)
        return "DIFF"

    await suggest_commit_message_for_task(
        vm_id="vm-1", task_id="t", project_id="p",
        provider="claude-code", model="sonnet",
        include_untracked=False,
        get_diff=_get_diff,
        assemble_prompt=_ok_assemble(),
        dispatch=_ok_dispatch(),
    )
    assert captured["vm_id"] == "vm-1"
    assert captured["task_id"] == "t"
    assert captured["include_untracked"] is False


@pytest.mark.asyncio
async def test_include_untracked_default_is_true() -> None:
    captured: dict[str, Any] = {}

    async def _get_diff(**kwargs: Any) -> str:
        captured.update(kwargs)
        return "DIFF"

    await suggest_commit_message_for_task(
        vm_id="vm-1", task_id="t", project_id="p",
        provider="claude-code", model="sonnet",
        get_diff=_get_diff,
        assemble_prompt=_ok_assemble(),
        dispatch=_ok_dispatch(),
    )
    assert captured["include_untracked"] is True


@pytest.mark.asyncio
async def test_caller_user_id_default_is_empty_string() -> None:
    """Empty caller_user_id makes the assembler request only non-draft
    conventions per graph-service convention."""
    captured: dict[str, Any] = {}

    async def _assemble(**kwargs: Any) -> str:
        captured.update(kwargs)
        return "P"

    await suggest_commit_message_for_task(
        vm_id="vm-1", task_id="t", project_id="p",
        provider="claude-code", model="sonnet",
        get_diff=_ok_get_diff(), assemble_prompt=_assemble,
        dispatch=_ok_dispatch(),
    )
    assert captured["caller_user_id"] == ""


# ---------------------------------------------------------------------------
# Exception propagation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_diff_dispatch_error_propagates_unchanged() -> None:
    async def _get_diff(**_: Any) -> str:
        raise GetDiffDispatchError("agent-gateway down")

    with pytest.raises(GetDiffDispatchError, match="agent-gateway down"):
        await suggest_commit_message_for_task(
            vm_id="vm-1", task_id="t", project_id="p",
            provider="claude-code", model="sonnet",
            get_diff=_get_diff,
            assemble_prompt=_ok_assemble(),
            dispatch=_ok_dispatch(),
        )


@pytest.mark.asyncio
async def test_empty_diff_value_error_propagates_for_4xx_mapping() -> None:
    """When `get_diff` returns "" (clean tree), the assembler raises
    ValueError — that must propagate so the api-gateway can map it to
    a 400 «no changes to commit» response. Glue MUST NOT silently
    swallow it into a successful (empty) commit message."""

    async def _assemble(**_: Any) -> str:
        # Mimic build_commit_message_prompt's empty-diff fail-fast.
        msg = "diff must be non-empty (nothing to summarise)"
        raise ValueError(msg)

    with pytest.raises(ValueError, match="diff"):
        await suggest_commit_message_for_task(
            vm_id="vm-1", task_id="t", project_id="p",
            provider="claude-code", model="sonnet",
            get_diff=_ok_get_diff(""),  # clean tree
            assemble_prompt=_assemble,
            dispatch=_ok_dispatch(),
        )


@pytest.mark.asyncio
async def test_dispatch_error_propagates_unchanged() -> None:
    async def _dispatch(**_: Any) -> str:
        raise CommitMessageDispatchError("runner crashed mid-turn")

    with pytest.raises(CommitMessageDispatchError, match="runner crashed"):
        await suggest_commit_message_for_task(
            vm_id="vm-1", task_id="t", project_id="p",
            provider="claude-code", model="sonnet",
            get_diff=_ok_get_diff(),
            assemble_prompt=_ok_assemble(),
            dispatch=_dispatch,
        )


@pytest.mark.asyncio
async def test_dispatch_not_called_when_get_diff_fails() -> None:
    """Fail-fast: if the diff fetch failed, we must not pay the LLM
    round-trip — dispatch must never be reached."""

    async def _get_diff(**_: Any) -> str:
        raise GetDiffDispatchError("down")

    dispatch = _ok_dispatch()
    with pytest.raises(GetDiffDispatchError):
        await suggest_commit_message_for_task(
            vm_id="vm-1", task_id="t", project_id="p",
            provider="claude-code", model="sonnet",
            get_diff=_get_diff,
            assemble_prompt=_ok_assemble(),
            dispatch=dispatch,
        )
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_dispatch_not_called_when_assembler_raises() -> None:
    """Same fail-fast for empty diff → ValueError from the assembler
    → don't bother the agent."""

    async def _assemble(**_: Any) -> str:
        msg = "diff must be non-empty (nothing to summarise)"
        raise ValueError(msg)

    dispatch = _ok_dispatch()
    with pytest.raises(ValueError):
        await suggest_commit_message_for_task(
            vm_id="vm-1", task_id="t", project_id="p",
            provider="claude-code", model="sonnet",
            get_diff=_ok_get_diff(""),
            assemble_prompt=_assemble,
            dispatch=dispatch,
        )
    dispatch.assert_not_awaited()
