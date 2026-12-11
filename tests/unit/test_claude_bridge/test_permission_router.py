"""Tests for PermissionRouter — the pending-future map that bridges
``PermissionGate.on_request`` (T7.2.e) and ``ClaudeCodeRunner.answer_permission``
(T7.1 stub being replaced in T7.2.f).
"""

from __future__ import annotations

import asyncio

import pytest
from claude_bridge.permission_router import PermissionRouter


class TestAwaitDecision:
    @pytest.mark.asyncio
    async def test_resolves_on_answer(self) -> None:
        router = PermissionRouter()
        # Spawn a waiter; resolve from outside.
        waiter = asyncio.create_task(
            router.await_decision(request_id="req-1", timeout=2.0),
        )
        await asyncio.sleep(0.01)  # let waiter register
        assert router.answer(request_id="req-1", decision="allow") is True
        assert await waiter == "allow"

    @pytest.mark.asyncio
    async def test_deny_propagates(self) -> None:
        router = PermissionRouter()
        waiter = asyncio.create_task(
            router.await_decision(request_id="req-2", timeout=2.0),
        )
        await asyncio.sleep(0.01)
        router.answer(request_id="req-2", decision="deny")
        assert await waiter == "deny"

    @pytest.mark.asyncio
    async def test_timeout_cleans_up_entry(self) -> None:
        # On timeout the future is removed from the pending map so a
        # late `answer` call doesn't try to resolve a stale entry.
        router = PermissionRouter()
        with pytest.raises(TimeoutError):
            await router.await_decision(request_id="req-3", timeout=0.05)
        assert "req-3" not in router.pending
        # Late answer is a no-op (returns False).
        assert router.answer(request_id="req-3", decision="allow") is False

    @pytest.mark.asyncio
    async def test_multiple_concurrent_waiters(self) -> None:
        router = PermissionRouter()
        a = asyncio.create_task(
            router.await_decision(request_id="r-a", timeout=2.0),
        )
        b = asyncio.create_task(
            router.await_decision(request_id="r-b", timeout=2.0),
        )
        c = asyncio.create_task(
            router.await_decision(request_id="r-c", timeout=2.0),
        )
        await asyncio.sleep(0.01)
        assert len(router.pending) == 3

        router.answer(request_id="r-b", decision="deny")
        router.answer(request_id="r-a", decision="allow")
        router.answer(request_id="r-c", decision="allow")

        assert (await a, await b, await c) == ("allow", "deny", "allow")
        assert len(router.pending) == 0

    @pytest.mark.asyncio
    async def test_duplicate_request_id_rejected(self) -> None:
        # Second registration with same id is a programmer bug — caller
        # should generate fresh uuid per request.
        router = PermissionRouter()
        first = asyncio.create_task(
            router.await_decision(request_id="r-dup", timeout=2.0),
        )
        await asyncio.sleep(0.01)
        with pytest.raises(ValueError, match="already pending"):
            await router.await_decision(request_id="r-dup", timeout=0.5)
        # First waiter still active.
        router.answer(request_id="r-dup", decision="allow")
        assert await first == "allow"


class TestAnswer:
    def test_unknown_request_id_returns_false(self) -> None:
        # `answer_permission` from UI may arrive after timeout/cancel;
        # router silently returns False rather than raising.
        router = PermissionRouter()
        assert router.answer(request_id="ghost", decision="allow") is False

    @pytest.mark.asyncio
    async def test_double_answer_is_idempotent(self) -> None:
        router = PermissionRouter()
        waiter = asyncio.create_task(
            router.await_decision(request_id="r-1", timeout=2.0),
        )
        await asyncio.sleep(0.01)
        assert router.answer(request_id="r-1", decision="allow") is True
        # Future already resolved; second answer is a no-op.
        assert router.answer(request_id="r-1", decision="deny") is False
        assert await waiter == "allow"

    def test_answer_with_invalid_decision_rejected(self) -> None:
        router = PermissionRouter()
        with pytest.raises(ValueError, match="decision"):
            router.answer(request_id="r-1", decision="maybe")

    @pytest.mark.asyncio
    async def test_cancel_cleans_up(self) -> None:
        # Caller-side cancellation (e.g. session closing) must remove
        # the entry so a subsequent `answer` doesn't see ghosts.
        router = PermissionRouter()
        task = asyncio.create_task(
            router.await_decision(request_id="r-cancel", timeout=10.0),
        )
        await asyncio.sleep(0.01)
        assert "r-cancel" in router.pending
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert "r-cancel" not in router.pending
