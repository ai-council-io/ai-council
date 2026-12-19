"""Unit tests for OAuthFlowProvider (T1.11.b.c, ADR-024 / P1.11).

The forge a person connects with their own credential is the tests' stand-in
(``user_scoped_stand_in``, under the listed name ``gitlab``): the flow provider is open
machinery, and the real forges of that family are the paid build's.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from ai_council_proto.ai_council.state.v1 import (
    CreateOAuthStateResponse,
    ForgeCredentialEntry,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
)
from ai_council_shared import outbound_url
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from forge_service import errors
from forge_service.config import Settings
from forge_service.connection_test import ConnectionTestResult
from forge_service.credential_resolver import ForgeCredentialResolver
from forge_service.crypto import TokenCipher
from forge_service.flow_provider import OAuthFlowProvider
from forge_service.forge_build import ForgeBuild
from forge_service.oauth import AuthorizationCodeFlow, GitHubAppInstallFlow
from forge_service.provider_table import ForgeTable
from forge_service.user_scoped import ForgeInstance

from tests.unit.test_forge_service.user_scoped_stand_in import (
    STAND_IN_TABLE,
    stand_in_edition,
    stand_in_forge,
    table_of,
)

SystemConfigGetter = Callable[[str], Awaitable[str | None]]


class _FakeCredClient:
    """In-memory ``GetForgeCredential`` stand-in for the credential resolver."""

    def __init__(
        self,
        *,
        client_id: str = "gl-client-id",
        client_secret: str = "gl-secret",
        base_url: str = "https://gitlab.example",
        found: bool = True,
        auth_method: str = "oauth_app",
    ) -> None:
        self._auth_method = auth_method
        self._client_id = client_id
        self._client_secret = client_secret
        self._base_url = base_url
        self.found = found
        #: Upstream reads. Lets a test tell "the cache was consulted" from
        #: "state-service was asked again" without reaching into the resolver.
        self.reads = 0

    async def get_forge_credential(
        self, get_forge_credential_request: GetForgeCredentialRequest,
    ) -> GetForgeCredentialResponse:
        self.reads += 1
        if not self.found:
            return GetForgeCredentialResponse(found=False)
        req = get_forge_credential_request
        return GetForgeCredentialResponse(
            found=True,
            entry=ForgeCredentialEntry(
                user_id=req.user_id,
                provider="gitlab",
                client_id=self._client_id,
                has_secret=bool(self._client_secret),
                base_url=self._base_url,
                auth_method=self._auth_method,
            ),
            client_secret=self._client_secret,
        )


def _rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


# Generated once for the connection-test cases that exercise App-JWT signing.
_PEM = _rsa_pem()


def _make_getter(values: dict[str, str | None]) -> SystemConfigGetter:
    async def get(key: str) -> str | None:
        return values.get(key)

    return get


def _settings() -> Settings:
    """Minimal settings — only deployment-level fields the provider reads
    (scopes). Credential fields are unused by the provider; system_config
    supplies them. The redirect_uri is passed per-call by the api-gateway,
    not held in settings."""
    return Settings(  # type: ignore[call-arg]
        token_encryption_keys=[Fernet.generate_key().decode("ascii")],
    )


def _full_creds() -> dict[str, str | None]:
    """system_config values. M3: GitLab ``client_id`` / ``client_secret``
    moved to the per-user credential resolver; only the deployment-global
    ``forge.gitlab.base_url`` stays here (alongside the GitHub keys)."""
    return {
        "forge.gitlab.base_url": "https://gitlab.example",
        "forge.github.app_id": "5107032",
        "forge.github.app_private_key_pem": _PEM,
    }


#: What `GET /app` answers (GitHub's "Get the authenticated app"): the App's slug and its page.
_APP = {
    "id": 5107032,
    "slug": "ai-council-local",
    "html_url": "https://github.com/apps/ai-council-local",
}


class _FakeState:
    """Stub satisfying both GitLab and GitHub flow Protocols (no calls made)."""

    async def create_o_auth_state(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def consume_o_auth_state(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def upsert_user_o_auth_token(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def delete_user_o_auth_token(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def upsert_forge_installation(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def delete_forge_installation(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def upsert_forge_token_connection(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def delete_forge_credential(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")


async def _noop_repos_fetcher(_installation_id: str) -> str:
    return "[]"


def _provider(
    *,
    creds: dict[str, str | None] | None = None,
    cred_client: _FakeCredClient | None = None,
    gitlab_http: httpx.AsyncClient | None = None,
    forges: ForgeTable = STAND_IN_TABLE,
) -> OAuthFlowProvider:
    getter = _make_getter(creds if creds is not None else _full_creds())
    resolver = ForgeCredentialResolver(
        state_client=cred_client if cred_client is not None else _FakeCredClient(),
    )
    return OAuthFlowProvider(
        build=ForgeBuild(settings=_settings(), forges=forges),
        cipher=TokenCipher([Fernet.generate_key()]),
        state_client=_FakeState(),
        system_config=getter,
        credential_resolver=resolver,
        repos_fetcher=_noop_repos_fetcher,
        http_client=gitlab_http,
    )


@pytest.mark.asyncio
class TestGetCodeFlow:
    async def test_a_pasted_token_has_no_code_flow(self) -> None:
        """A user connected with a pasted token has no application to run the code flow
        with (ADR-213): the road reads that as "not an application" and asks the token
        connector instead, rather than building a flow over an empty client_id."""
        provider = _provider(cred_client=_FakeCredClient(
            client_id="", client_secret="", auth_method="personal_token",
        ))
        try:
            assert await provider.get_code_flow("gitlab", "u-1") is None
        finally:
            await provider.close()

    async def test_returns_flow_when_all_creds_present(self) -> None:
        provider = _provider()
        try:
            flow = await provider.get_code_flow("gitlab", "u-1")
            assert isinstance(flow, AuthorizationCodeFlow)
        finally:
            await provider.close()

    async def test_returns_none_when_client_id_missing(self) -> None:
        provider = _provider(cred_client=_FakeCredClient(client_id=""))
        try:
            flow = await provider.get_code_flow("gitlab", "u-1")
            assert flow is None
        finally:
            await provider.close()

    async def test_returns_none_when_client_secret_missing(self) -> None:
        provider = _provider(cred_client=_FakeCredClient(client_secret=""))
        try:
            flow = await provider.get_code_flow("gitlab", "u-1")
            assert flow is None
        finally:
            await provider.close()

    async def test_returns_none_when_credential_row_absent(self) -> None:
        provider = _provider(cred_client=_FakeCredClient(found=False))
        try:
            flow = await provider.get_code_flow("gitlab", "u-1")
            assert flow is None
        finally:
            await provider.close()

    async def test_returns_none_when_the_user_row_has_no_base_url(self) -> None:
        """The instance is part of the user's application, not the deployment.

        Since migration 044 there is no deployment-wide GitLab config to gate
        on: a row without its instance is simply an unconfigured user.
        """
        provider = _provider(
            cred_client=_FakeCredClient(
                client_id="cid", client_secret="sec", base_url="",
            ),
        )
        try:
            assert await provider.get_code_flow("gitlab", "u-1") is None
        finally:
            await provider.close()

    async def test_returns_fresh_flow_per_call(self) -> None:
        """Two consecutive calls return distinct flow instances —
        rebuilding ensures rotated creds reach the next caller."""
        provider = _provider()
        try:
            a = await provider.get_code_flow("gitlab", "u-1")
            b = await provider.get_code_flow("gitlab", "u-1")
            assert a is not None
            assert b is not None
            assert a is not b
        finally:
            await provider.close()

    async def test_share_owned_httpx_client_across_flows(self) -> None:
        """All flows share the same httpx client (factory-pattern) —
        amortises TCP/TLS setup; tests reach in to assert the identity."""
        injected = httpx.AsyncClient(timeout=5.0)
        provider = _provider(gitlab_http=injected)
        try:
            a = await provider.get_code_flow("gitlab", "u-1")
            b = await provider.get_code_flow("gitlab", "u-1")
            assert a is not None and b is not None
            assert a._deps.http_client is b._deps.http_client  # noqa: SLF001
            assert a._deps.http_client is injected  # noqa: SLF001
        finally:
            await provider.close()
            await injected.aclose()


@pytest.mark.asyncio
class TestGetCodeCompletionFlow:
    """The callback path builds a flow WITHOUT a user_id; per-user creds
    are resolved inside ``complete_flow`` after the state is consumed."""

    async def test_returns_flow_without_any_deployment_config(self) -> None:
        provider = _provider()
        try:
            flow = await provider.get_code_completion_flow("gitlab")
            assert isinstance(flow, AuthorizationCodeFlow)
            # The resolver is threaded in so complete_flow can resolve
            # per-user creds post-consume.
            assert flow._deps.credential_resolver is not None  # noqa: SLF001
        finally:
            await provider.close()

    async def test_still_returns_a_flow_with_no_system_config_at_all(self) -> None:
        """There is no deployment-wide gate left to fail on.

        The consuming user is unknown until the one-time state is consumed, so
        gating construction would mean gating on something not yet knowable.
        ``complete_flow`` consumes first and answers "not configured for this
        user" afterwards, which keeps the state consumed exactly once.
        """
        provider = _provider(creds={})
        try:
            flow = await provider.get_code_completion_flow("gitlab")
            assert isinstance(flow, AuthorizationCodeFlow)
        finally:
            await provider.close()


class _RecordingState(_FakeState):
    """Accepts the CSRF state an install start stores."""

    def __init__(self) -> None:
        self.created: list[str] = []

    async def create_o_auth_state(self, *args: Any, **kwargs: Any) -> Any:
        request = args[0] if args else next(iter(kwargs.values()))
        self.created.append(request.state)
        return CreateOAuthStateResponse()


@pytest.mark.asyncio
class TestGetGitHubFlow:
    """The App is its ID and private key; its slug and page are GitHub's to name (2026-09-28)."""

    async def test_returns_flow_when_the_app_id_and_key_are_set(self) -> None:
        provider = _provider()
        try:
            flow = await provider.get_github_flow()
            assert isinstance(flow, GitHubAppInstallFlow)
        finally:
            await provider.close()

    @pytest.mark.parametrize(
        "missing", ["forge.github.app_id", "forge.github.app_private_key_pem"],
    )
    async def test_returns_none_without_either_half(self, missing: str) -> None:
        creds = _full_creds()
        creds[missing] = None
        provider = _provider(creds=creds)
        try:
            assert await provider.get_github_flow() is None
        finally:
            await provider.close()

    async def test_no_slug_is_asked_for(self) -> None:
        asked: list[str] = []
        values = _full_creds()

        async def getter(key: str) -> str | None:
            asked.append(key)
            return values.get(key)

        provider = OAuthFlowProvider(
            build=ForgeBuild(settings=_settings(), forges=STAND_IN_TABLE),
            cipher=TokenCipher([Fernet.generate_key()]),
            state_client=_FakeState(),
            system_config=getter,
            credential_resolver=ForgeCredentialResolver(state_client=_FakeCredClient()),
            repos_fetcher=_noop_repos_fetcher,
        )
        try:
            assert await provider.get_github_flow() is not None
            assert "forge.github.app_slug" not in asked
        finally:
            await provider.close()

    async def test_the_install_link_is_the_page_github_names(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            outbound_url, "_default_resolver", lambda _host: ["140.82.112.6"],
        )
        reads: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            reads.append(str(request.url))
            return httpx.Response(200, json=_APP)

        state = _RecordingState()
        provider = OAuthFlowProvider(
            build=ForgeBuild(settings=_settings(), forges=STAND_IN_TABLE),
            cipher=TokenCipher([Fernet.generate_key()]),
            state_client=state,
            system_config=_make_getter(_full_creds()),
            credential_resolver=ForgeCredentialResolver(state_client=_FakeCredClient()),
            repos_fetcher=_noop_repos_fetcher,
            http_client=_mock_http(handler),
        )
        try:
            first = await provider.get_github_flow()
            second = await provider.get_github_flow()
            assert first is not None and second is not None
            a = await first.start_flow("u-1", "")
            b = await second.start_flow("u-1", "")
        finally:
            await provider.close()

        assert a.authorize_url.startswith(
            "https://github.com/apps/ai-council-local/installations/new?state=",
        )
        assert b.authorize_url.startswith("https://github.com/apps/ai-council-local/")
        # One read of the App per credential: a second install does not ask GitHub again.
        assert reads == ["https://api.github.com/app"]
        assert len(state.created) == 2

    async def test_returns_fresh_flow_per_call(self) -> None:
        provider = _provider()
        try:
            a = await provider.get_github_flow()
            b = await provider.get_github_flow()
            assert a is not None and b is not None
            assert a is not b
        finally:
            await provider.close()


@pytest.mark.asyncio
class TestLifecycle:
    async def test_close_is_idempotent(self) -> None:
        provider = _provider()
        await provider.close()
        await provider.close()  # second is no-op

    async def test_close_closes_owned_http_client(self) -> None:
        provider = _provider()
        # Reach in to inspect the client we own.
        owned = provider._http  # noqa: SLF001
        github = provider._github_http  # noqa: SLF001
        assert github is not owned
        await provider.close()
        assert owned.is_closed and github.is_closed

    async def test_close_does_not_close_injected_http_client(self) -> None:
        injected = httpx.AsyncClient()
        provider = _provider(gitlab_http=injected)
        await provider.close()
        assert not injected.is_closed
        await injected.aclose()

    async def test_get_flow_after_close_raises(self) -> None:
        provider = _provider()
        await provider.close()
        with pytest.raises(RuntimeError, match="closed"):
            await provider.get_code_flow("gitlab", "u-1")
        with pytest.raises(RuntimeError, match="closed"):
            await provider.get_code_completion_flow("gitlab")
        with pytest.raises(RuntimeError, match="closed"):
            await provider.get_github_flow()


def _mock_http(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
class TestTestConnection:
    """OAuthFlowProvider.test_connection (T1.11.c.iii)."""

    async def test_a_forge_not_set_up_returns_ok_false_in_one_sentence(self) -> None:
        # No per-user credential row → not configured; an inline result, not a raise, in the
        # one sentence forge-service has for it (`errors.not_set_up`).
        provider = _provider(cred_client=_FakeCredClient(found=False))
        result = await provider.test_connection("u-1", "gitlab")
        assert result.ok is False
        assert result.error_message == errors.not_set_up("gitlab")

    async def test_a_configured_forge_is_probed_by_its_edition_at_the_user_s_instance(self) -> None:
        """Test connection runs the probe of the edition that answers at the user's own
        instance, over the provider's shared client, and hands back what the probe said."""
        asked: list[tuple[str, httpx.AsyncClient]] = []

        async def probe(instance: ForgeInstance, http: httpx.AsyncClient) -> ConnectionTestResult:
            asked.append((instance.instance_url, http))
            return ConnectionTestResult(ok=False, error_message="the probe's own words")

        forge = stand_in_forge(edition=stand_in_edition(probe=probe))
        shared = httpx.AsyncClient()
        provider = _provider(gitlab_http=shared, forges=table_of(forge))
        result = await provider.test_connection("u-1", "gitlab")
        assert result == ConnectionTestResult(ok=False, error_message="the probe's own words")
        assert asked == [("https://gitlab.example", shared)]
        await provider.close()
        await shared.aclose()

    async def test_github_not_configured_returns_ok_false(self) -> None:
        provider = _provider(creds={"forge.gitlab.base_url": "https://gitlab.example"})
        result = await provider.test_connection("u-1", "github")
        assert result.ok is False
        assert "not configured" in result.error_message.lower()

    async def test_github_configured_inline_pem_probes_app_endpoint(self) -> None:
        captured: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            return httpx.Response(200, json=_APP)

        creds = {
            **_full_creds(),
            "forge.github.app_id": "123456",
            "forge.github.app_private_key_pem": _PEM,
        }
        provider = _provider(creds=creds, gitlab_http=_mock_http(handler))
        result = await provider.test_connection("u-1", "github")
        assert result.ok is True
        assert captured["url"] == "https://api.github.com/app"
        await provider.close()

    async def test_github_file_fallback_pem_is_used_when_inline_absent(
        self, tmp_path: Path,
    ) -> None:
        pem_file = tmp_path / "app.pem"
        pem_file.write_text(_PEM, encoding="utf-8")
        settings = Settings(  # type: ignore[call-arg]
            token_encryption_keys=[Fernet.generate_key().decode("ascii")],
            github_app_private_key_path=str(pem_file),
        )
        getter = _make_getter({
            "forge.github.app_id": "123456",
            "forge.github.app_private_key_pem": None,  # force file fallback
        })
        provider = OAuthFlowProvider(
            build=ForgeBuild(settings=settings, forges=STAND_IN_TABLE),
            cipher=TokenCipher([Fernet.generate_key()]),
            state_client=_FakeState(),
            system_config=getter,
            credential_resolver=ForgeCredentialResolver(
                state_client=_FakeCredClient(),
            ),
            repos_fetcher=_noop_repos_fetcher,
            http_client=_mock_http(lambda _r: httpx.Response(200, json=_APP)),
        )
        result = await provider.test_connection("u-1", "github")
        assert result.ok is True
        await provider.close()

    async def test_unknown_provider_returns_ok_false(self) -> None:
        provider = _provider()
        result = await provider.test_connection("u-1", "no-such-forge")
        assert result.ok is False
        assert "unknown provider" in result.error_message.lower()


@pytest.mark.asyncio
class TestAFreshCredentialIsSeenImmediately:
    """A user-initiated check must not be answered from a stale negative.

    Reported live 2026-08-24: the operator saved GitLab credentials, pressed
    TEST, and got *"GitLab is not configured for this user"* — then the same
    button worked a minute later. The resolver caches NEGATIVES for 60 s and the
    settings page fills that cache when it loads (`providers/status` resolves),
    so the save was invisible to the very next click.

    `ForgeCredentialResolver.invalidate(user_id)` was built for this — its
    docstring says "so a credential rotation can drop the cached tuple without
    waiting for the TTL" — and had no caller anywhere in the repository.
    """

    @staticmethod
    def _reachable(monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
        monkeypatch.setattr(
            outbound_url, "_default_resolver", lambda _host: ["93.184.216.34"],
        )
        return _mock_http(
            lambda _request: httpx.Response(401, json={"message": "401 Unauthorized"}),
        )

    async def test_pressing_test_after_saving_sees_the_new_credential(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        cred = _FakeCredClient(found=False)
        provider = _provider(cred_client=cred, gitlab_http=self._reachable(monkeypatch))

        # 1. The settings page loads and resolves — a negative is now cached.
        assert (await provider.test_connection("u-1", "gitlab")).ok is False
        # 2. The user saves their OAuth app.
        cred.found = True
        # 3. The very next click must see it.
        assert (await provider.test_connection("u-1", "gitlab")).ok is True

        await provider.close()

    async def test_connect_after_saving_builds_a_flow(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The same trap on the neighbouring button: CONNECT resolves too."""
        cred = _FakeCredClient(found=False)
        provider = _provider(cred_client=cred, gitlab_http=self._reachable(monkeypatch))

        assert await provider.get_code_flow("gitlab", "u-1") is None
        cred.found = True
        assert await provider.get_code_flow("gitlab", "u-1") is not None

        await provider.close()

    async def test_the_cache_itself_is_not_disabled(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The control, and it is what keeps the fix honest.

        Only the two manual paths invalidate. Without this, "always ask
        upstream" would pass every assertion above while quietly removing the
        caching those paths' machine-side neighbours rely on.
        """
        cred = _FakeCredClient(found=True)
        provider = _provider(cred_client=cred, gitlab_http=self._reachable(monkeypatch))
        resolver = provider._credential_resolver  # noqa: SLF001 - the subject

        await resolver.get_credential("u-2", "gitlab")
        await resolver.get_credential("u-2", "gitlab")

        assert cred.reads == 1, "a plain resolve must still be served from cache"

        await provider.close()
