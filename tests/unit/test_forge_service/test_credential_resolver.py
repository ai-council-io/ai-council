"""Unit tests for ForgeCredentialResolver (M3, ADR-024).

Per-user GitLab OAuth-app credential resolution: ``base_url`` from the
deployment-global system_config getter, ``client_id`` / ``client_secret``
from the per-user state-service ``GetForgeCredential`` RPC, cached per
user with a monotonic TTL and negative caching.
"""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

import pytest
from ai_council_proto.ai_council.state.v1 import (
    ForgeCredentialEntry,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
)
from ai_council_shared.forge_providers import AuthMethod
from forge_service.credential_resolver import ForgeCredentialResolver, UserForgeCredential

SystemConfigGetter = Callable[[str], Awaitable[str | None]]


class _FakeStateCredClient:
    """In-memory ``GetForgeCredential`` stand-in.

    Seeded per ``(user_id, provider)``; records call count so cache-hit
    assertions can verify state-service is not re-hit.
    """

    def __init__(self) -> None:
        self.calls: list[GetForgeCredentialRequest] = []
        self._rows: dict[tuple[str, str], tuple[str, str, str]] = {}

    def seed(
        self,
        *,
        user_id: str,
        client_id: str,
        client_secret: str,
        base_url: str = "https://gitlab.example",
    ) -> None:
        # base_url lands on the SAME row as the pair (migration 044): an
        # application and the instance that issued it are one unit.
        self._rows[(user_id, "gitlab")] = (client_id, client_secret, base_url)

    async def get_forge_credential(
        self, get_forge_credential_request: GetForgeCredentialRequest,
    ) -> GetForgeCredentialResponse:
        self.calls.append(get_forge_credential_request)
        req = get_forge_credential_request
        row = self._rows.get((req.user_id, req.provider))
        if row is None:
            return GetForgeCredentialResponse(found=False)
        client_id, client_secret, base_url = row
        return GetForgeCredentialResponse(
            found=True,
            entry=ForgeCredentialEntry(
                user_id=req.user_id,
                provider=req.provider,
                client_id=client_id,
                has_secret=bool(client_secret),
                base_url=base_url,
            ),
            client_secret=client_secret,
        )


class _Clock:
    """Manually advanced monotonic clock for deterministic TTL tests."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def _resolver(
    state: _FakeStateCredClient,
    *,
    ttl_seconds: float = 60.0,
    clock: Callable[[], float] | None = None,
) -> ForgeCredentialResolver:
    return ForgeCredentialResolver(
        state_client=state,
        ttl_seconds=ttl_seconds,
        clock=clock if clock is not None else time.monotonic,
    )


@pytest.mark.asyncio
class TestGetGitLabCredential:
    async def test_returns_creds_when_all_present(self) -> None:
        state = _FakeStateCredClient()
        state.seed(user_id="u-1", client_id="cid", client_secret="csecret")
        resolver = _resolver(state)
        creds = await resolver.get_credential("u-1", "gitlab")
        assert creds == UserForgeCredential(
            auth_method=AuthMethod.OAUTH_APP,
            client_id="cid",
            client_secret="csecret",
            base_url="https://gitlab.example",
        )

    async def test_base_url_comes_from_the_user_row(self) -> None:
        """Two users of one Council may sit on different GitLabs."""
        state = _FakeStateCredClient()
        state.seed(
            user_id="u-1", client_id="cid", client_secret="csecret",
            base_url="https://gl.internal:8443",
        )
        state.seed(
            user_id="u-2", client_id="cid2", client_secret="csecret2",
            base_url="https://gitlab.com",
        )
        resolver = _resolver(state)

        first = await resolver.get_credential("u-1", "gitlab")
        second = await resolver.get_credential("u-2", "gitlab")

        assert first is not None
        assert second is not None
        assert first.base_url == "https://gl.internal:8443"
        assert second.base_url == "https://gitlab.com"

    async def test_returns_none_when_row_has_no_base_url(self) -> None:
        """An application without its instance is unusable, not half-usable.

        A client_id is issued BY an instance; on any other one it is rejected.
        So an incomplete row resolves to "not configured" rather than to a
        triple with a blank host that would fail later at the authorize.
        """
        state = _FakeStateCredClient()
        state.seed(
            user_id="u-1", client_id="cid", client_secret="csecret", base_url="",
        )
        assert await _resolver(state).get_credential("u-1", "gitlab") is None

    async def test_returns_none_when_credential_not_found(self) -> None:
        state = _FakeStateCredClient()  # no rows seeded
        resolver = _resolver(state)
        assert await resolver.get_credential("u-1", "gitlab") is None

    async def test_returns_none_when_client_id_empty(self) -> None:
        state = _FakeStateCredClient()
        state.seed(user_id="u-1", client_id="", client_secret="csecret")
        resolver = _resolver(state)
        assert await resolver.get_credential("u-1", "gitlab") is None

    async def test_returns_none_when_client_secret_empty(self) -> None:
        state = _FakeStateCredClient()
        state.seed(user_id="u-1", client_id="cid", client_secret="")
        resolver = _resolver(state)
        assert await resolver.get_credential("u-1", "gitlab") is None


@pytest.mark.asyncio
class TestCaching:
    async def test_second_call_hits_cache_not_state(self) -> None:
        state = _FakeStateCredClient()
        state.seed(user_id="u-1", client_id="cid", client_secret="csecret")
        resolver = _resolver(state)
        await resolver.get_credential("u-1", "gitlab")
        await resolver.get_credential("u-1", "gitlab")
        await resolver.get_credential("u-1", "gitlab")
        assert len(state.calls) == 1

    async def test_negative_result_is_cached(self) -> None:
        state = _FakeStateCredClient()  # not found
        resolver = _resolver(state)
        assert await resolver.get_credential("u-1", "gitlab") is None
        assert await resolver.get_credential("u-1", "gitlab") is None
        # Still exactly one upstream fetch — None is negatively cached.
        assert len(state.calls) == 1

    async def test_ttl_expiry_refetches(self) -> None:
        state = _FakeStateCredClient()
        state.seed(user_id="u-1", client_id="cid", client_secret="csecret")
        clock = _Clock()
        resolver = _resolver(state, ttl_seconds=60.0, clock=clock)
        await resolver.get_credential("u-1", "gitlab")
        assert len(state.calls) == 1
        # Within TTL — cache hit.
        clock.advance(59.0)
        await resolver.get_credential("u-1", "gitlab")
        assert len(state.calls) == 1
        # Past TTL — refetch.
        clock.advance(2.0)
        await resolver.get_credential("u-1", "gitlab")
        assert len(state.calls) == 2

    async def test_invalidate_forces_refetch(self) -> None:
        state = _FakeStateCredClient()
        state.seed(user_id="u-1", client_id="cid", client_secret="csecret")
        resolver = _resolver(state)
        await resolver.get_credential("u-1", "gitlab")
        assert len(state.calls) == 1
        resolver.invalidate("u-1")
        await resolver.get_credential("u-1", "gitlab")
        assert len(state.calls) == 2

    async def test_invalidate_reflects_rotated_creds(self) -> None:
        state = _FakeStateCredClient()
        state.seed(user_id="u-1", client_id="old", client_secret="s1")
        resolver = _resolver(state)
        first = await resolver.get_credential("u-1", "gitlab")
        assert first is not None and first.client_id == "old"
        # Rotate the row, then invalidate — next read reflects the change.
        state.seed(user_id="u-1", client_id="new", client_secret="s2")
        resolver.invalidate("u-1")
        second = await resolver.get_credential("u-1", "gitlab")
        assert second is not None and second.client_id == "new"

    async def test_invalidate_unknown_user_is_noop(self) -> None:
        resolver = _resolver(_FakeStateCredClient())
        resolver.invalidate("never-cached")  # must not raise

    async def test_clear_drops_all_entries(self) -> None:
        state = _FakeStateCredClient()
        state.seed(user_id="u-1", client_id="cid", client_secret="csecret")
        state.seed(user_id="u-2", client_id="cid2", client_secret="csecret2")
        resolver = _resolver(state)
        await resolver.get_credential("u-1", "gitlab")
        await resolver.get_credential("u-2", "gitlab")
        resolver.clear()
        await resolver.get_credential("u-1", "gitlab")
        await resolver.get_credential("u-2", "gitlab")
        assert len(state.calls) == 4

    async def test_distinct_users_cached_independently(self) -> None:
        state = _FakeStateCredClient()
        state.seed(user_id="u-1", client_id="cid1", client_secret="s1")
        state.seed(user_id="u-2", client_id="cid2", client_secret="s2")
        resolver = _resolver(state)
        c1 = await resolver.get_credential("u-1", "gitlab")
        c2 = await resolver.get_credential("u-2", "gitlab")
        assert c1 is not None and c1.client_id == "cid1"
        assert c2 is not None and c2.client_id == "cid2"
        # One fetch per distinct user; a repeat of u-1 must stay cached.
        await resolver.get_credential("u-1", "gitlab")
        assert len(state.calls) == 2
