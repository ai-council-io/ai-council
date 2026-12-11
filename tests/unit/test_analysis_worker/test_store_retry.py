"""Tests for the storage transient-gRPC retry wrapper (``_with_store_retry``)."""

from __future__ import annotations

import pytest
from analysis_worker import storage
from analysis_worker.storage import _STORE_MAX_ATTEMPTS, _with_store_retry
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus


@pytest.fixture(autouse=True)
def _no_backoff_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zero out the retry backoff so tests don't actually sleep."""
    monkeypatch.setattr(
        storage, "_STORE_RETRY_BACKOFF_S", (0.0,) * _STORE_MAX_ATTEMPTS,
    )


@pytest.mark.asyncio
class TestWithStoreRetry:
    async def test_returns_on_first_success(self) -> None:
        calls = 0

        async def attempt() -> str:
            nonlocal calls
            calls += 1
            return "ok"

        assert await _with_store_retry(attempt, what="graph(L3)") == "ok"
        assert calls == 1

    async def test_retries_transient_then_succeeds(self) -> None:
        calls = 0

        async def attempt() -> str:
            nonlocal calls
            calls += 1
            if calls < 2:
                raise GRPCError(GRPCStatus.UNAVAILABLE, "half-open", None)
            return "ok"

        assert await _with_store_retry(attempt, what="graph(L3)") == "ok"
        assert calls == 2

    async def test_connection_error_is_retried(self) -> None:
        calls = 0

        async def attempt() -> str:
            nonlocal calls
            calls += 1
            if calls < 2:
                raise ConnectionResetError("peer reset")
            return "ok"

        assert await _with_store_retry(attempt, what="graph(L3)") == "ok"
        assert calls == 2

    async def test_non_transient_propagates_without_retry(self) -> None:
        calls = 0

        async def attempt() -> str:
            nonlocal calls
            calls += 1
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "bad node", None)

        with pytest.raises(GRPCError) as ei:
            await _with_store_retry(attempt, what="graph(L3)")
        assert ei.value.status == GRPCStatus.INVALID_ARGUMENT
        assert calls == 1  # client fault → no retry

    async def test_gives_up_after_max_attempts(self) -> None:
        calls = 0

        async def attempt() -> str:
            nonlocal calls
            calls += 1
            raise GRPCError(GRPCStatus.DEADLINE_EXCEEDED, "still hung", None)

        with pytest.raises(GRPCError) as ei:
            await _with_store_retry(attempt, what="graph(L3)")
        assert ei.value.status == GRPCStatus.DEADLINE_EXCEEDED
        assert calls == _STORE_MAX_ATTEMPTS
