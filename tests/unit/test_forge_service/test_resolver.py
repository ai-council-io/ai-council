"""FactoryAdapterResolver tests (T1.5.e.vi.a, ADR-024).

The forge a person connects with their own credential is the tests' stand-in
(``user_scoped_stand_in``, under the listed name ``gitlab``): the resolver is open machinery,
and the real forges of that family are the paid build's.

Covers both provider paths + caching + close semantics + GitHub
multi-installation disambiguation.  The resolver is mostly composition
over already-tested primitives (``ForgeProviderFactory``,
``state_service.list_forge_installations``, adapter ctors), so tests
verify the composition shape rather than the token-exchange bytes.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator

import httpx
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    ForgeCredentialEntry,
    ForgeInstallation,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
    ListForgeInstallationsRequest,
    ListForgeInstallationsResponse,
)
from ai_council_shared.forge_providers import AuthMethod, forge_provider
from cryptography.fernet import Fernet
from forge_service.adapter import PushToken
from forge_service.config import Settings
from forge_service.credential_resolver import ForgeCredentialResolver, UserForgeCredential
from forge_service.crypto import TokenCipher
from forge_service.factory import ForgeProviderFactory
from forge_service.forge_build import ForgeBuild
from forge_service.github.adapter import GitHubAdapter
from forge_service.provider_table import ForgeTable
from forge_service.resolver import FactoryAdapterResolver
from forge_service.user_scoped import ForgeInstance

from tests.unit.test_forge_service.user_scoped_stand_in import (
    STAND_IN_TABLE,
    StandInAdapter,
    stand_in_forge,
    table_of,
    with_edition,
)

# --------------------------------------------------------------------------- #
# Fakes                                                                       #
# --------------------------------------------------------------------------- #


class _FakeStateInstallsClient:
    """Only the RPCs the resolver touches."""

    def __init__(self) -> None:
        self.list_calls: list[ListForgeInstallationsRequest] = []
        self._installations: dict[tuple[str, str], list[ForgeInstallation]] = {}

    def seed(self, *, user_id: str, installations: list[ForgeInstallation]) -> None:
        self._installations[(user_id, "github")] = installations

    async def list_forge_installations(
        self,
        list_forge_installations_request: ListForgeInstallationsRequest,
    ) -> ListForgeInstallationsResponse:
        self.list_calls.append(list_forge_installations_request)
        req = list_forge_installations_request
        key = (req.user_id, req.provider)
        return ListForgeInstallationsResponse(
            installations=self._installations.get(key, []),
        )

    # Factory expects this — it never reaches the wire here because no
    # gitlab flows refresh during the resolver unit tests, but the
    # Protocol surface has to match.
    async def get_user_o_auth_token(self, *args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        raise AssertionError("get_user_o_auth_token not expected in resolver tests")

    async def upsert_user_o_auth_token(self, *args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        raise AssertionError("upsert_user_o_auth_token not expected in resolver tests")

    # M3: the factory resolves per-user GitLab creds through the
    # credential resolver, which reads this RPC.  Serve the same static
    # creds ``_settings_with_both_forges`` used to bake into Settings.
    async def get_forge_credential(
        self, get_forge_credential_request: GetForgeCredentialRequest,
    ) -> GetForgeCredentialResponse:
        req = get_forge_credential_request
        return GetForgeCredentialResponse(
            found=True,
            entry=ForgeCredentialEntry(
                user_id=req.user_id,
                provider="gitlab",
                client_id="client-abc",
                has_secret=True,
                base_url="https://gitlab.example",
            ),
            client_secret="secret-xyz",
        )


def _make_installation(
    *,
    installation_id: str,
    repos_json: str,
    user_id: str = "u-1",
) -> ForgeInstallation:
    return ForgeInstallation(
        id=f"row-{installation_id}",
        user_id=user_id,
        provider="github",
        installation_id=installation_id,
        repos_json=repos_json,
        created_at=Timestamp(seconds=1),
    )


def _settings_with_both_forges() -> Settings:
    return Settings(  # type: ignore[call-arg]
        token_encryption_keys=[Fernet.generate_key().decode("ascii")],
        github_app_id="42",
        github_app_private_key_pem=(
            # A throwaway RSA key generated just for tests — not used to
            # sign anything that hits the network in this file (resolver
            # tests don't exercise the mint endpoint).  Factory requires
            # it to construct GitHubInstallationTokenProvider.
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "MIIBOgIBAAJBAKj34GkxFhD90vcNLYLInFEX6Ppy1tPf9Cnzj4p4WGeKLs1Pt8Q\n"
            "CkUYeveEc2rK2C0xyYk4BR3xN1R2KZsSPGzVsCAwEAAQJAIJLixBy2qpFoS4DSm\n"
            "UUJhIo2CwKycJ1UWKkV7L9dZE3YQJBAMWPSL/3XwGsWZgvqvEhFmvsQbK6IM1PS\n"
            "-----END RSA PRIVATE KEY-----"
        ),
        github_api_base_url="https://api.github.example",
    )


def _build_resolver(
    *,
    clock: object | None = None,
) -> tuple[
    FactoryAdapterResolver,
    ForgeProviderFactory,
    _FakeStateInstallsClient,
]:
    settings = _settings_with_both_forges()
    cipher = TokenCipher([Fernet.generate_key()])
    state = _FakeStateInstallsClient()
    # T1.11.b.b: provider creds come from a system_config getter, not
    # Settings.  This test stub serves the same values
    # ``_settings_with_both_forges`` used to put in Settings env.
    static_creds = {
        "forge.github.app_id": settings.github_app_id,
        "forge.github.app_private_key_pem": settings.github_app_private_key_pem,
    }

    async def system_config_get(key: str) -> str | None:
        return static_creds.get(key)

    credential_resolver = ForgeCredentialResolver(
        state_client=state,  # type: ignore[arg-type]
    )
    factory = ForgeProviderFactory(
        build=ForgeBuild(settings=settings, forges=STAND_IN_TABLE),
        cipher=cipher,
        state_client=state,  # type: ignore[arg-type]
        system_config=system_config_get,
        credential_resolver=credential_resolver,
    )
    resolver_kwargs: dict[str, object] = {
        "factory": factory,
        "state_client": state,
        "github_api_base_url": settings.github_api_base_url,
    }
    if clock is not None:
        resolver_kwargs["clock"] = clock
    resolver = FactoryAdapterResolver(**resolver_kwargs)  # type: ignore[arg-type]
    return resolver, factory, state


# --------------------------------------------------------------------------- #
# A forge connected with the user's own credential (the stand-in)            #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestResolveAUserScopedForge:
    async def test_builds_the_forge_s_own_adapter(self) -> None:
        resolver, _factory, _state = _build_resolver()
        adapter = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert isinstance(adapter, StandInAdapter)
        assert adapter.provider == "gitlab"
        await resolver.close()

    async def test_same_user_returns_cached_adapter(self) -> None:
        resolver, _factory, _state = _build_resolver()
        first = await resolver.resolve(user_id="u-1", provider="gitlab")
        second = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert first is second
        await resolver.close()

    async def test_different_users_get_distinct_adapters(self) -> None:
        resolver, _factory, _state = _build_resolver()
        a = await resolver.resolve(user_id="u-1", provider="gitlab")
        b = await resolver.resolve(user_id="u-2", provider="gitlab")
        assert a is not b
        await resolver.close()

    async def test_matching_instance_resolves(self) -> None:
        resolver, _factory, _state = _build_resolver()
        adapter = await resolver.resolve(
            user_id="u-1", provider="gitlab", expected_host="gitlab.example",
        )
        assert isinstance(adapter, StandInAdapter)
        await resolver.close()

    async def test_refuses_an_adapter_for_another_instance(self) -> None:
        """The whole point of pairing the app with its instance.

        Analysis runs under the project owner with a fallback to the
        requester. Once the instance became per-user those two can differ, and
        a token minted on the wrong GitLab is perfectly VALID — git would fail
        against the repository with an opaque auth error that reads as broken
        credentials rather than a mismatched forge. Refuse instead, naming
        both hosts.
        """
        resolver, _factory, _state = _build_resolver()
        with pytest.raises(RuntimeError) as exc:
            await resolver.resolve(
                user_id="u-1", provider="gitlab", expected_host="other.example",
            )
        assert "other.example" in str(exc.value)
        assert "gitlab.example" in str(exc.value)
        await resolver.close()

    async def test_a_link_to_this_councils_github_is_sent_to_github(self) -> None:
        """A GitHub link pasted on the GitLab road names the forge that serves it.

        For another host the remedy above is right: it may be another GitLab, and an
        application registered there opens it. The GitHub this Council talks to is not a
        GitLab at all, so "register an application on github.com" sends a person nowhere
        (measured 2026-09-28 in the New Project dialog with keycloak's link).
        """
        resolver, _factory, _state = _build_resolver()
        with pytest.raises(RuntimeError) as exc:
            await resolver.resolve(
                user_id="u-1", provider="gitlab", expected_host="github.example",
            )
        assert "choose GitHub" in str(exc.value)
        assert "register an application" not in str(exc.value)
        await resolver.close()

    async def test_a_warm_adapter_is_checked_too(self) -> None:
        """A cached adapter must not slip past the instance check."""
        resolver, _factory, _state = _build_resolver()
        await resolver.resolve(user_id="u-1", provider="gitlab")  # warm it
        with pytest.raises(RuntimeError):
            await resolver.resolve(
                user_id="u-1", provider="gitlab", expected_host="other.example",
            )
        await resolver.close()

    async def test_empty_expected_host_skips_the_check(self) -> None:
        """Callers with no repository in hand, and local-provider repos."""
        resolver, _factory, _state = _build_resolver()
        adapter = await resolver.resolve(
            user_id="u-1", provider="gitlab", expected_host="",
        )
        assert isinstance(adapter, StandInAdapter)
        await resolver.close()


# --------------------------------------------------------------------------- #
# GitHub path                                                                 #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestResolveGitHub:
    async def test_single_installation_happy_path(self) -> None:
        resolver, _factory, state = _build_resolver()
        state.seed(
            user_id="u-1",
            installations=[
                _make_installation(
                    installation_id="100",
                    repos_json=json.dumps([{"full_name": "acme/alpha"}]),
                ),
            ],
        )
        adapter = await resolver.resolve(
            user_id="u-1", provider="github", provider_repo_id="acme/alpha",
        )
        assert isinstance(adapter, GitHubAdapter)
        assert adapter.provider == "github"
        # state-service lookup happened exactly once.
        assert len(state.list_calls) == 1
        await resolver.close()

    async def test_zero_installations_raises(self) -> None:
        resolver, _factory, _state = _build_resolver()
        with pytest.raises(RuntimeError, match="no GitHub"):
            await resolver.resolve(user_id="u-1", provider="github")
        await resolver.close()

    async def test_multi_install_no_repo_id_raises(self) -> None:
        resolver, _factory, state = _build_resolver()
        state.seed(
            user_id="u-1",
            installations=[
                _make_installation(installation_id="100", repos_json="[]"),
                _make_installation(installation_id="200", repos_json="[]"),
            ],
        )
        with pytest.raises(RuntimeError, match="disambiguat"):
            await resolver.resolve(
                user_id="u-1", provider="github", provider_repo_id=None,
            )
        await resolver.close()

    async def test_multi_install_picks_by_full_name(self) -> None:
        resolver, _factory, state = _build_resolver()
        state.seed(
            user_id="u-1",
            installations=[
                _make_installation(
                    installation_id="100",
                    repos_json=json.dumps([{"full_name": "personal/dotfiles"}]),
                ),
                _make_installation(
                    installation_id="200",
                    repos_json=json.dumps([{"full_name": "acme/alpha"}]),
                ),
            ],
        )
        a = await resolver.resolve(
            user_id="u-1", provider="github", provider_repo_id="acme/alpha",
        )
        b = await resolver.resolve(
            user_id="u-1", provider="github", provider_repo_id="personal/dotfiles",
        )
        # Distinct installations → distinct adapters.
        assert a is not b
        await resolver.close()

    async def test_repo_not_in_any_installation_raises(self) -> None:
        resolver, _factory, state = _build_resolver()
        state.seed(
            user_id="u-1",
            installations=[
                _make_installation(
                    installation_id="100",
                    repos_json=json.dumps([{"full_name": "acme/alpha"}]),
                ),
                _make_installation(
                    installation_id="200",
                    repos_json=json.dumps([{"full_name": "acme/beta"}]),
                ),
            ],
        )
        with pytest.raises(RuntimeError, match="not found"):
            await resolver.resolve(
                user_id="u-1",
                provider="github",
                provider_repo_id="acme/unknown",
            )
        await resolver.close()

    async def test_malformed_repos_json_skipped(self) -> None:
        """Malformed repos_json on one installation doesn't poison lookup.

        The resolver must still find the repo on a sibling installation
        with well-formed JSON.  Silently skipping matches the state-
        service contract — repos_json is opaque to state-service, so
        garbage-in-DB is not impossible.
        """
        resolver, _factory, state = _build_resolver()
        state.seed(
            user_id="u-1",
            installations=[
                _make_installation(
                    installation_id="100",
                    repos_json="this is not json",
                ),
                _make_installation(
                    installation_id="200",
                    repos_json=json.dumps([{"full_name": "acme/alpha"}]),
                ),
            ],
        )
        adapter = await resolver.resolve(
            user_id="u-1", provider="github", provider_repo_id="acme/alpha",
        )
        assert isinstance(adapter, GitHubAdapter)
        await resolver.close()

    async def test_same_installation_returns_cached_adapter(self) -> None:
        resolver, _factory, state = _build_resolver()
        state.seed(
            user_id="u-1",
            installations=[
                _make_installation(
                    installation_id="100",
                    repos_json=json.dumps([{"full_name": "acme/alpha"}]),
                ),
            ],
        )
        a = await resolver.resolve(
            user_id="u-1", provider="github", provider_repo_id="acme/alpha",
        )
        b = await resolver.resolve(
            user_id="u-1", provider="github", provider_repo_id="acme/alpha",
        )
        assert a is b
        await resolver.close()


@pytest.mark.asyncio
class TestGitHubAccessIntent:
    """ADR-172: which installation serves a repository depends on what the call DOES.

    GitHub serves a public repository to any installation token, so a READ of a repository
    none of the user's installations holds — keycloak/keycloak, pasted by link — can go
    through any of them. A WRITE cannot: it needs the App installed on that repository's
    owner, and saying so beats letting GitHub answer an opaque 403/422 later.
    """

    @staticmethod
    def _two_installations(state: _FakeStateInstallsClient) -> None:
        state.seed(
            user_id="u-1",
            installations=[
                _make_installation(
                    installation_id="100",
                    repos_json=json.dumps([{"full_name": "acme/alpha"}]),
                ),
                _make_installation(
                    installation_id="200",
                    repos_json=json.dumps([{"full_name": "acme/beta"}]),
                ),
            ],
        )

    async def test_a_read_of_a_repository_no_installation_holds_uses_the_first(self) -> None:
        resolver, _factory, state = _build_resolver()
        self._two_installations(state)
        adapter = await resolver.resolve(
            user_id="u-1", provider="github",
            provider_repo_id="keycloak/keycloak", access="read",
        )
        first = await resolver.resolve(
            user_id="u-1", provider="github", installation_id="100", access="read",
        )
        assert adapter is first
        await resolver.close()

    async def test_a_write_to_a_repository_no_installation_holds_is_refused(self) -> None:
        resolver, _factory, state = _build_resolver()
        self._two_installations(state)
        with pytest.raises(RuntimeError) as exc:
            await resolver.resolve(
                user_id="u-1", provider="github",
                provider_repo_id="keycloak/keycloak", access="write",
            )
        assert "keycloak/keycloak" in str(exc.value)
        assert "install the App" in str(exc.value)
        await resolver.close()

    async def test_a_named_installation_is_used_without_a_repository(self) -> None:
        """The repo picker lists ONE installation's repositories; with two it must say which."""
        resolver, _factory, state = _build_resolver()
        self._two_installations(state)
        second = await resolver.resolve(
            user_id="u-1", provider="github", installation_id="200", access="read",
        )
        by_repo = await resolver.resolve(
            user_id="u-1", provider="github", provider_repo_id="acme/beta", access="read",
        )
        assert second is by_repo
        await resolver.close()

    async def test_a_read_naming_no_repository_uses_the_first_installation(self) -> None:
        """The connection-health probe: can an installation token be used at all.

        With two installations it used to refuse ("repo-scoped call needed"), and the
        New Task dialog read that refusal as an unreachable forge.
        """
        resolver, _factory, state = _build_resolver()
        self._two_installations(state)
        adapter = await resolver.resolve(user_id="u-1", provider="github", access="read")
        first = await resolver.resolve(
            user_id="u-1", provider="github", installation_id="100", access="read",
        )
        assert adapter is first
        await resolver.close()

    async def test_an_installation_the_user_does_not_have_is_refused(self) -> None:
        resolver, _factory, state = _build_resolver()
        self._two_installations(state)
        with pytest.raises(RuntimeError, match="300"):
            await resolver.resolve(
                user_id="u-1", provider="github", installation_id="300", access="read",
            )
        await resolver.close()

    async def test_a_link_to_another_host_is_refused_before_any_lookup(self) -> None:
        resolver, _factory, state = _build_resolver()
        self._two_installations(state)
        with pytest.raises(RuntimeError) as exc:
            await resolver.resolve(
                user_id="u-1", provider="github", provider_repo_id="acme/alpha",
                expected_host="gitlab.com", access="read",
            )
        # Both hosts named: the one the link points at, and the one Council talks to.
        assert "gitlab.com" in str(exc.value)
        assert "github.example" in str(exc.value)
        # And both remedies: the link may be a repository of a forge connected with the
        # user's own credential, pasted on the GitHub road — every such forge is named —
        # or a repository on another GitHub.
        assert "choose" in str(exc.value)
        for key in STAND_IN_TABLE.user_scoped:
            assert forge_provider(key).display_name in str(exc.value)
        assert "another GitHub" in str(exc.value)
        assert state.list_calls == []
        await resolver.close()

    async def test_the_web_host_of_the_configured_api_is_the_expected_one(self) -> None:
        """`api.<host>` serves `<host>`: the canonical URL of a repository names the web host."""
        resolver, _factory, state = _build_resolver()
        self._two_installations(state)
        adapter = await resolver.resolve(
            user_id="u-1", provider="github", provider_repo_id="acme/alpha",
            expected_host="github.example", access="write",
        )
        assert isinstance(adapter, GitHubAdapter)
        await resolver.close()


# --------------------------------------------------------------------------- #
# Close + lifecycle                                                           #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestCloseLifecycle:
    async def test_close_idempotent(self) -> None:
        resolver, _factory, _state = _build_resolver()
        await resolver.resolve(user_id="u-1", provider="gitlab")
        await resolver.close()
        await resolver.close()  # must not raise

    async def test_resolve_after_close_raises(self) -> None:
        resolver, _factory, _state = _build_resolver()
        await resolver.close()
        with pytest.raises(RuntimeError, match="closed"):
            await resolver.resolve(user_id="u-1", provider="gitlab")

    async def test_unsupported_provider_raises(self) -> None:
        resolver, _factory, _state = _build_resolver()
        with pytest.raises(RuntimeError, match="unsupported provider"):
            await resolver.resolve(user_id="u-1", provider="no-such-forge")
        await resolver.close()

    async def test_close_closes_httpx_clients(self) -> None:
        """After close, per-user httpx clients are aclosed (no leak warnings)."""
        resolver, _factory, _state = _build_resolver()
        adapter = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert isinstance(adapter, StandInAdapter)
        # Inspection via private _client is fine for a test — this is a
        # lifecycle guard, not behavioural coverage.
        client = adapter._client  # noqa: SLF001
        assert not client.is_closed
        await resolver.close()
        # Run one event-loop turn so pending aclose coroutines settle.
        await asyncio.sleep(0)
        assert client.is_closed


# --------------------------------------------------------------------------- #
# User-scoped adapter-cache TTL (M3 — bounds rotation staleness)               #
# --------------------------------------------------------------------------- #


class _Clock:
    """Manually advanced monotonic clock for deterministic TTL tests."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class _StubTokenProvider:
    """Minimal ``TokenProvider`` — only ``base_url`` matters to the resolver."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url

    async def get_access_token(self) -> str:
        return "access-token"

    async def refresh_access_token(self, _rejected_token: str | None = None, /) -> str:
        return "access-token"

    async def mint_push_token(self) -> PushToken:
        raise AssertionError("mint_push_token not expected in resolver tests")


class _StubUserScopedFactory:
    """Factory stub whose instance ``base_url`` a test can rotate at will."""

    def __init__(self, base_url: str = "https://gitlab.example", forges: ForgeTable = STAND_IN_TABLE) -> None:
        self.base_url = base_url
        self.forges = forges
        self.generation = 0

    async def adapter_credentials(self, provider: str, user_id: str) -> UserForgeCredential:  # noqa: ARG002
        return UserForgeCredential(AuthMethod.OAUTH_APP, "app", "secret", self.base_url, "revision")

    def token_provider_for(
        self, user_id: str, creds: UserForgeCredential, at: ForgeInstance,  # noqa: ARG002
    ) -> _StubTokenProvider:
        return _StubTokenProvider(creds.base_url)

    def connection_generation(self, provider: str, user_id: str) -> int:  # noqa: ARG002
        return self.generation

    def user_forge_at(self, provider: str, instance_url: str) -> ForgeInstance:
        return self.forges.user_scoped[provider].at(Settings(), instance_url)  # type: ignore[call-arg]


class _EditionsOwnAuth(httpx.Auth):
    """An edition's own auth flow, told apart from any other by its class."""

    def __init__(self, token_provider: object) -> None:
        self.token_provider = token_provider

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        yield request


def _build_stub_resolver(
    clock: _Clock, forges: ForgeTable = STAND_IN_TABLE,
) -> tuple[FactoryAdapterResolver, _StubUserScopedFactory]:
    """Resolver over a stub factory — for tests that drive ``base_url``."""
    factory = _StubUserScopedFactory(forges=forges)
    resolver = FactoryAdapterResolver(
        factory=factory,  # type: ignore[arg-type]
        state_client=_FakeStateInstallsClient(),  # type: ignore[arg-type]
        github_api_base_url="https://api.github.example",
        clock=clock,
    )
    return resolver, factory


@pytest.mark.asyncio
class TestUserScopedAdapterTTL:
    async def test_within_ttl_returns_cached_adapter(self) -> None:
        clock = _Clock()
        resolver, _factory, _state = _build_resolver(clock=clock)
        first = await resolver.resolve(user_id="u-1", provider="gitlab")
        clock.advance(59.0)
        second = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert first is second
        await resolver.close()

    async def test_a_connect_rebuilds_a_warm_adapter_on_the_same_client(self) -> None:
        """A connect empties the user's credential cache (ADR-213): the next resolve, still
        inside the TTL, rebuilds the adapter — the token provider may be of another kind now —
        while the fd-owning transport is reused, the origin being the same."""
        clock = _Clock()
        resolver, factory, _state = _build_resolver(clock=clock)
        first = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert isinstance(first, StandInAdapter)
        assert await resolver.resolve(user_id="u-1", provider="gitlab") is first
        factory._credential_resolver.invalidate("u-1", "gitlab")  # noqa: SLF001 — what a connect calls
        clock.advance(1.0)
        second = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert second is not first
        assert isinstance(second, StandInAdapter)
        assert second._client is first._client  # noqa: SLF001
        await resolver.close()

    async def test_expired_entry_rebuilds_adapter_but_reuses_client(self) -> None:
        """A TTL rebuild swaps the adapter, NOT the fd-owning httpx client.

        The adapter (and its token provider) is rebuilt so a credential
        rotation propagates; the transport is reused because the origin did
        not change. Rebuilding it per TTL is what leaked connection pools
        until the process hit EMFILE (2026-07-23).
        """
        clock = _Clock()
        resolver, _factory, _state = _build_resolver(clock=clock)
        first = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert isinstance(first, StandInAdapter)
        old_client = first._client  # noqa: SLF001
        clock.advance(61.0)
        second = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert second is not first
        assert isinstance(second, StandInAdapter)
        assert second._client is old_client  # noqa: SLF001 — same transport
        # Nothing was displaced, so nothing is pending closure.
        assert resolver._retired == []  # noqa: SLF001
        await asyncio.sleep(0)
        assert not old_client.is_closed
        await resolver.close()
        await asyncio.sleep(0)
        assert old_client.is_closed

    async def test_a_reused_client_keeps_the_auth_its_edition_speaks(self) -> None:
        """A TTL rebuild re-points the reused transport at the fresh token provider — with the
        EDITION's auth flow, not a generic one. An edition may judge a 401 its own way (Bitbucket
        Data Center answers 401 to a valid token lacking a permission, ADR-213), so a generic
        Bearer flow put on the reused client would refresh a healthy token. The edition here is a
        stand-in whose auth is its own class."""
        forges = table_of(with_edition(stand_in_forge(provider="bitbucket"), auth=_EditionsOwnAuth))
        clock = _Clock()
        resolver, factory = _build_stub_resolver(clock, forges)
        factory.base_url = "https://forge.example.test"
        first = await resolver.resolve(user_id="u-1", provider="bitbucket")
        clock.advance(61.0)
        second = await resolver.resolve(user_id="u-1", provider="bitbucket")
        client = second._client  # type: ignore[attr-defined]  # noqa: SLF001
        assert second is not first
        assert client is first._client  # type: ignore[attr-defined]  # noqa: SLF001
        assert isinstance(client.auth, _EditionsOwnAuth)
        await resolver.close()

    async def test_repeated_ttl_rebuilds_do_not_accumulate_clients(self) -> None:
        """Regression (2026-07-23 EMFILE): fds must not grow with uptime.

        Each 60s TTL cycle used to retire one httpx client that was only
        aclosed at shutdown, so a long-lived process accumulated one leaked
        connection pool per minute of forge traffic until it ran out of file
        descriptors and every forge RPC started failing.
        """
        clock = _Clock()
        resolver, _factory, _state = _build_resolver(clock=clock)
        first = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert isinstance(first, StandInAdapter)
        client = first._client  # noqa: SLF001
        for _ in range(50):
            clock.advance(61.0)
            adapter = await resolver.resolve(user_id="u-1", provider="gitlab")
            assert isinstance(adapter, StandInAdapter)
            assert adapter._client is client  # noqa: SLF001
        assert resolver._retired == []  # noqa: SLF001
        assert not client.is_closed
        await resolver.close()

    async def test_expired_client_stays_open_for_concurrent_holder(self) -> None:
        """A TTL rebuild must not cut off a concurrent same-user caller.

        Simulates a caller that resolved v1 and still holds it (across awaits)
        when the entry expires and a second resolve rebuilds v2. The v1 client
        must remain open and usable right after the rebuild, so the in-flight
        request isn't aborted.
        """
        clock = _Clock()
        resolver, _factory, _state = _build_resolver(clock=clock)
        v1 = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert isinstance(v1, StandInAdapter)
        v1_client = v1._client  # noqa: SLF001
        clock.advance(61.0)
        v2 = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert v2 is not v1
        await asyncio.sleep(0)
        # The concurrent holder's client is still usable — not cut off.
        assert not v1_client.is_closed
        await resolver.close()

    async def test_base_url_change_retires_and_rebuilds_client(self) -> None:
        """An origin rotation must displace the client.

        Pooled connections point at the old host, so the transport cannot be
        reused — but it is retired, not aclosed under a possible concurrent
        holder.
        """
        clock = _Clock()
        resolver, factory = _build_stub_resolver(clock)
        first = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert isinstance(first, StandInAdapter)
        old_client = first._client  # noqa: SLF001
        factory.base_url = "https://gitlab.moved.example"
        clock.advance(61.0)
        second = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert isinstance(second, StandInAdapter)
        assert second._client is not old_client  # noqa: SLF001
        assert str(second._client.base_url).rstrip("/") == (  # noqa: SLF001
            "https://gitlab.moved.example"
        )
        # Retired with a grace window, not aclosed under a concurrent holder.
        await asyncio.sleep(0)
        assert not old_client.is_closed
        await resolver.close()
        await asyncio.sleep(0)
        assert old_client.is_closed

    async def test_retired_client_is_closed_after_grace_window(self) -> None:
        """The grace window must expire — otherwise retirement is still a leak."""
        clock = _Clock()
        resolver, _factory = _build_stub_resolver(clock)
        first = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert isinstance(first, StandInAdapter)
        old_client = first._client  # noqa: SLF001
        await resolver.invalidate_user("gitlab", "u-1")
        # Still inside the grace window: a concurrent holder may be mid-request.
        clock.advance(60.0)
        await resolver.resolve(user_id="u-1", provider="gitlab")
        await asyncio.sleep(0)
        assert not old_client.is_closed
        # Past it: the next resolve sweeps the retired client.
        clock.advance(FactoryAdapterResolver._RETIRED_CLIENT_GRACE_SECONDS)  # noqa: SLF001
        await resolver.resolve(user_id="u-1", provider="gitlab")
        await asyncio.sleep(0)
        assert old_client.is_closed
        assert resolver._retired == []  # noqa: SLF001
        await resolver.close()

    async def test_invalidating_a_user_retires_and_rebuilds(self) -> None:
        resolver, _factory, _state = _build_resolver()
        first = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert isinstance(first, StandInAdapter)
        old_client = first._client  # noqa: SLF001
        await resolver.invalidate_user("gitlab", "u-1")
        await asyncio.sleep(0)
        # Retired, not aclosed on the invalidate path (concurrent holders safe).
        assert not old_client.is_closed
        # Next resolve rebuilds a fresh adapter on a fresh transport.
        second = await resolver.resolve(user_id="u-1", provider="gitlab")
        assert second is not first
        assert isinstance(second, StandInAdapter)
        assert second._client is not old_client  # noqa: SLF001
        # The retired client is aclosed at shutdown.
        await resolver.close()
        await asyncio.sleep(0)
        assert old_client.is_closed

    async def test_invalidating_an_unknown_user_is_a_noop(self) -> None:
        resolver, _factory, _state = _build_resolver()
        await resolver.invalidate_user("gitlab", "never-resolved")  # must not raise
        await resolver.close()
