"""Unit tests for SystemConfigReader cache (T1.11.b.a, ADR-024 / P1.11)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetSystemConfigResponse,
    SystemConfigEntry,
)
from forge_service.system_config_cache import SystemConfigReader


def _ok_response(value: str) -> GetSystemConfigResponse:
    return GetSystemConfigResponse(
        value=value,
        found=True,
        entry=SystemConfigEntry(key="forge.gitlab.client_id"),
    )


def _not_found_response() -> GetSystemConfigResponse:
    return GetSystemConfigResponse(found=False)


@pytest.fixture
def state_client() -> MagicMock:
    client = MagicMock()
    client.get_system_config = AsyncMock()
    return client


@pytest.fixture
def reader(state_client: MagicMock) -> SystemConfigReader:
    return SystemConfigReader(state_client=state_client, ttl_seconds=60.0)


@pytest.mark.asyncio
class TestSystemConfigReader:
    async def test_first_call_fetches_from_state_service(
        self, reader: SystemConfigReader, state_client: MagicMock,
    ) -> None:
        state_client.get_system_config.return_value = _ok_response("client-abc")
        value = await reader.get("forge.gitlab.client_id")
        assert value == "client-abc"
        assert state_client.get_system_config.await_count == 1

    async def test_second_call_within_ttl_uses_cache(
        self, reader: SystemConfigReader, state_client: MagicMock,
    ) -> None:
        state_client.get_system_config.return_value = _ok_response("v1")
        await reader.get("forge.gitlab.client_id")
        await reader.get("forge.gitlab.client_id")
        await reader.get("forge.gitlab.client_id")
        assert state_client.get_system_config.await_count == 1

    async def test_call_after_ttl_refetches(
        self, state_client: MagicMock,
    ) -> None:
        # ttl=0 effectively disables caching; every call goes to backend.
        reader = SystemConfigReader(state_client=state_client, ttl_seconds=0.0)
        state_client.get_system_config.side_effect = [
            _ok_response("v1"),
            _ok_response("v2"),
        ]
        first = await reader.get("forge.gitlab.client_id")
        second = await reader.get("forge.gitlab.client_id")
        assert first == "v1"
        assert second == "v2"
        assert state_client.get_system_config.await_count == 2

    async def test_not_found_is_cached_as_none(
        self, reader: SystemConfigReader, state_client: MagicMock,
    ) -> None:
        state_client.get_system_config.return_value = _not_found_response()
        first = await reader.get("forge.gitlab.client_id")
        second = await reader.get("forge.gitlab.client_id")
        assert first is None
        assert second is None
        assert state_client.get_system_config.await_count == 1

    async def test_different_keys_cache_independently(
        self, reader: SystemConfigReader, state_client: MagicMock,
    ) -> None:
        state_client.get_system_config.side_effect = [
            _ok_response("gitlab-id"),
            _ok_response("github-app-id"),
        ]
        v1 = await reader.get("forge.gitlab.client_id")
        v2 = await reader.get("forge.github.app_id")
        assert v1 == "gitlab-id"
        assert v2 == "github-app-id"
        assert state_client.get_system_config.await_count == 2

    async def test_concurrent_calls_dedup_to_one_fetch(
        self, reader: SystemConfigReader, state_client: MagicMock,
    ) -> None:
        """Two coroutines requesting the same uncached key share one fetch.

        Otherwise every cold call from the hot path would multiply
        upstream pressure on state-service for no benefit.
        """
        gate = asyncio.Event()

        async def slow_fetch(_req: object) -> GetSystemConfigResponse:
            await gate.wait()
            return _ok_response("the-secret")

        state_client.get_system_config.side_effect = slow_fetch

        task_a = asyncio.create_task(reader.get("forge.gitlab.client_id"))
        task_b = asyncio.create_task(reader.get("forge.gitlab.client_id"))
        # Give both a tick to enter the lock
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        gate.set()
        a, b = await asyncio.gather(task_a, task_b)

        assert a == "the-secret"
        assert b == "the-secret"
        assert state_client.get_system_config.await_count == 1

    async def test_failed_precondition_propagates_and_does_not_cache(
        self, reader: SystemConfigReader, state_client: MagicMock,
    ) -> None:
        """Misconfig (no encryption keys) must surface to caller; a
        retry after operator fixes the env should hit state-service
        again, not a stale cached error."""
        err = grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            "system_config encryption keys are not configured",
        )
        state_client.get_system_config.side_effect = [err, _ok_response("v1")]
        with pytest.raises(grpclib.GRPCError):
            await reader.get("forge.gitlab.client_id")

        # Recovery: second call hits state-service again.
        value = await reader.get("forge.gitlab.client_id")
        assert value == "v1"
        assert state_client.get_system_config.await_count == 2

    async def test_invalidate_drops_cached_entry(
        self, reader: SystemConfigReader, state_client: MagicMock,
    ) -> None:
        state_client.get_system_config.side_effect = [
            _ok_response("v1"),
            _ok_response("v2"),
        ]
        first = await reader.get("forge.gitlab.client_id")
        await reader.invalidate("forge.gitlab.client_id")
        second = await reader.get("forge.gitlab.client_id")
        assert first == "v1"
        assert second == "v2"
        assert state_client.get_system_config.await_count == 2

    async def test_a_fresh_read_asks_again_and_refreshes_the_cache(
        self, reader: SystemConfigReader, state_client: MagicMock,
    ) -> None:
        """A read a person waits on is fresh, and what it read serves everyone after it.

        Measured 2026-09-28 on Settings → Git Forges: the page loaded, the reader cached "no
        App", the admin saved the App — and the install button stayed "not configured" until a
        reload, because every read inside the next minute was answered from that entry.
        """
        state_client.get_system_config.side_effect = [
            _not_found_response(),
            _ok_response("5107032"),
        ]
        assert await reader.get("forge.github.app_id") is None
        assert await reader.get_fresh("forge.github.app_id") == "5107032"
        # The hot path, which reads through the cache, now sees the new value too.
        assert await reader.get("forge.github.app_id") == "5107032"
        assert state_client.get_system_config.await_count == 2

    async def test_invalidate_unknown_key_is_noop(
        self, reader: SystemConfigReader,
    ) -> None:
        # Should not raise — invalidating a never-cached key is benign.
        await reader.invalidate("forge.gitlab.client_id")

    async def test_clear_drops_all_entries(
        self, reader: SystemConfigReader, state_client: MagicMock,
    ) -> None:
        state_client.get_system_config.side_effect = [
            _ok_response("v1"),
            _ok_response("v2"),
            _ok_response("v3"),
            _ok_response("v4"),
        ]
        await reader.get("forge.gitlab.client_id")
        await reader.get("forge.github.app_id")
        await reader.clear()
        await reader.get("forge.gitlab.client_id")
        await reader.get("forge.github.app_id")
        assert state_client.get_system_config.await_count == 4

    async def test_concurrent_calls_for_different_keys_run_in_parallel(
        self, reader: SystemConfigReader, state_client: MagicMock,
    ) -> None:
        """Locks are per-key, not global — two distinct keys must not
        serialise on each other."""
        order: list[str] = []
        gate_a = asyncio.Event()

        async def fetch(req: object) -> GetSystemConfigResponse:
            key = req.key  # type: ignore[attr-defined]
            order.append(f"start:{key}")
            if key == "forge.gitlab.client_id":
                await gate_a.wait()
            order.append(f"done:{key}")
            return _ok_response(f"value-of-{key}")

        state_client.get_system_config.side_effect = fetch

        task_a = asyncio.create_task(reader.get("forge.gitlab.client_id"))
        task_b = asyncio.create_task(reader.get("forge.github.app_id"))
        # Let task_b finish before task_a is unblocked.
        await asyncio.sleep(0.01)
        # task_b must have completed despite task_a holding its own lock.
        assert "done:forge.github.app_id" in order
        gate_a.set()
        await asyncio.gather(task_a, task_b)
