"""Tests for QuestionRouter — the free-text/structured sibling of
PermissionRouter that bridges the runner's ``can_use_tool`` question handler
and ``ClaudeCodeRunner.answer_question`` (Mode 5 control protocol)."""

from __future__ import annotations

import asyncio

import pytest
from claude_bridge.question_router import QuestionRouter


class TestAwaitAnswer:
    @pytest.mark.asyncio
    async def test_resolves_on_answer(self) -> None:
        router = QuestionRouter()
        waiter = asyncio.create_task(
            router.await_answer(question_id="q-1", timeout=2.0),
        )
        await asyncio.sleep(0.01)  # let waiter register
        assert router.answer(question_id="q-1", answer="PostgreSQL") is True
        assert await waiter == "PostgreSQL"

    @pytest.mark.asyncio
    async def test_empty_answer_is_valid(self) -> None:
        # An empty answer means "no additional context" — must NOT be rejected.
        router = QuestionRouter()
        waiter = asyncio.create_task(
            router.await_answer(question_id="q-2", timeout=2.0),
        )
        await asyncio.sleep(0.01)
        assert router.answer(question_id="q-2", answer="") is True
        assert await waiter == ""

    @pytest.mark.asyncio
    async def test_waits_indefinitely_when_timeout_none(self) -> None:
        # The control protocol imposes no timeout; timeout=None must wait
        # rather than raise. Resolve after a delay longer than any default.
        router = QuestionRouter()
        waiter = asyncio.create_task(
            router.await_answer(question_id="q-inf", timeout=None),
        )
        await asyncio.sleep(0.1)
        assert "q-inf" in router.pending  # still waiting, not timed out
        router.answer(question_id="q-inf", answer="late but fine")
        assert await waiter == "late but fine"

    @pytest.mark.asyncio
    async def test_timeout_cleans_up_entry(self) -> None:
        router = QuestionRouter()
        with pytest.raises(TimeoutError):
            await router.await_answer(question_id="q-3", timeout=0.05)
        assert "q-3" not in router.pending
        assert router.answer(question_id="q-3", answer="x") is False

    @pytest.mark.asyncio
    async def test_multiple_concurrent_waiters(self) -> None:
        router = QuestionRouter()
        a = asyncio.create_task(router.await_answer(question_id="q-a", timeout=2.0))
        b = asyncio.create_task(router.await_answer(question_id="q-b", timeout=2.0))
        await asyncio.sleep(0.01)
        assert len(router.pending) == 2
        router.answer(question_id="q-b", answer="B")
        router.answer(question_id="q-a", answer="A")
        assert (await a, await b) == ("A", "B")
        assert len(router.pending) == 0

    @pytest.mark.asyncio
    async def test_duplicate_question_id_rejected(self) -> None:
        router = QuestionRouter()
        first = asyncio.create_task(
            router.await_answer(question_id="q-dup", timeout=2.0),
        )
        await asyncio.sleep(0.01)
        with pytest.raises(ValueError, match="already pending"):
            await router.await_answer(question_id="q-dup", timeout=0.5)
        router.answer(question_id="q-dup", answer="ok")
        assert await first == "ok"


class TestAnswer:
    def test_unknown_question_id_returns_false(self) -> None:
        router = QuestionRouter()
        assert router.answer(question_id="ghost", answer="x") is False

    @pytest.mark.asyncio
    async def test_double_answer_is_idempotent(self) -> None:
        router = QuestionRouter()
        waiter = asyncio.create_task(
            router.await_answer(question_id="q-1", timeout=2.0),
        )
        await asyncio.sleep(0.01)
        assert router.answer(question_id="q-1", answer="first") is True
        assert router.answer(question_id="q-1", answer="second") is False
        assert await waiter == "first"

    @pytest.mark.asyncio
    async def test_cancel_cleans_up(self) -> None:
        router = QuestionRouter()
        task = asyncio.create_task(
            router.await_answer(question_id="q-cancel", timeout=10.0),
        )
        await asyncio.sleep(0.01)
        assert "q-cancel" in router.pending
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert "q-cancel" not in router.pending


class TestResolveAndDetach:
    """Phase B (AI Chat): unblock a turn parked on a question when the human
    answer can no longer come — a user cancel/supersede (transient
    ``resolve_pending``) or the chat WS closing (terminal ``detach``)."""

    @pytest.mark.asyncio
    async def test_resolve_pending_unblocks_all_waiters(self) -> None:
        router = QuestionRouter()
        a = asyncio.create_task(router.await_answer(question_id="q-a", timeout=10.0))
        b = asyncio.create_task(router.await_answer(question_id="q-b", timeout=10.0))
        await asyncio.sleep(0.01)

        assert router.resolve_pending("") == 2
        assert await a == ""
        assert await b == ""

    @pytest.mark.asyncio
    async def test_resolve_pending_is_transient(self) -> None:
        """After resolve_pending the router is still usable for the next turn —
        a fresh question blocks normally (not auto-resolved)."""
        router = QuestionRouter()
        first = asyncio.create_task(router.await_answer(question_id="q1", timeout=10.0))
        await asyncio.sleep(0.01)
        router.resolve_pending("")
        assert await first == ""

        second = asyncio.create_task(router.await_answer(question_id="q2", timeout=10.0))
        await asyncio.sleep(0.01)
        assert not second.done(), "router auto-resolved a NEW question — not transient"
        assert router.answer(question_id="q2", answer="real") is True
        assert await second == "real"

    @pytest.mark.asyncio
    async def test_detach_unblocks_pending_and_latches(self) -> None:
        router = QuestionRouter()
        pending = asyncio.create_task(router.await_answer(question_id="q1", timeout=10.0))
        await asyncio.sleep(0.01)

        assert router.detach() == 1
        assert await pending == ""
        # Latched: any FURTHER question resolves immediately (the channel is gone).
        assert await router.await_answer(question_id="q2") == ""
        assert "q2" not in router.pending
