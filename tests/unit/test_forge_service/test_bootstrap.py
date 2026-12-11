"""ForgeServiceDeps bootstrap tests (T1.5.e.vi.c, ADR-024).

Covers composition wiring — how :func:`build_forge_deps` assembles
TokenCipher + ForgeProviderFactory + FactoryAdapterResolver + optional
OAuth flow handlers + ForgeServicer.  Concrete behaviour of each piece
lives in its own test file; here we only assert the graph is correctly
shaped and resources are released on shutdown.

The bootstrap accepts a ``state_stub``-shaped object via the ``state_client``
parameter.  Tests pass a minimal fake that satisfies every Protocol
used downstream (it needn't respond to calls — composition tests don't
invoke any RPC except the repos_fetcher closure test).
"""
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from ai_council_proto.ai_council.state.v1 import (
    ForgeCredentialEntry,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
    GetSystemConfigRequest,
    GetSystemConfigResponse,
    ListForgeInstallationsRequest,
    ListForgeInstallationsResponse,
    SystemConfigEntry,
)
from cryptography.fernet import Fernet
from forge_service.bootstrap import ForgeServiceDeps, build_forge_deps
from forge_service.config import Settings
from forge_service.oauth import AuthorizationCodeFlow, GitHubAppInstallFlow

# --------------------------------------------------------------------------- #
# Helpers                                                                     #
# --------------------------------------------------------------------------- #

# A throwaway RSA private key. Bootstrap requires *some* PEM string for
# GitHub config to pass ctor validation; we never sign anything that
# reaches the network in these tests.
_TEST_GITHUB_PEM = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIBOgIBAAJBAKj34GkxFhD90vcNLYLInFEX6Ppy1tPf9Cnzj4p4WGeKLs1Pt8Q\n"
    "CkUYeveEc2rK2C0xyYk4BR3xN1R2KZsSPGzVsCAwEAAQJAIJLixBy2qpFoS4DSm\n"
    "UUJhIo2CwKycJ1UWKkV7L9dZE3YQJBAMWPSL/3XwGsWZgvqvEhFmvsQbK6IM1PS\n"
    "-----END RSA PRIVATE KEY-----"
)


class _FakeStateStub:
    """Minimal stub satisfying every Protocol the bootstrap wires.

    The bootstrap only assembles — it doesn't call these.  Invocation
    happens later, in tests that exercise concrete handlers.

    T1.11.b.b: the factory now reads provider credentials from
    state-service ``system_config`` via ``GetSystemConfig``.  We
    surface ``found=false`` by default so factory builds raise
    ``RuntimeError`` cleanly; the ``TestReposFetcher`` test injects a
    custom ``system_config_values`` dict to populate the keys
    ``_read_github_creds`` needs.
    """

    def __init__(
        self,
        system_config_values: dict[str, str] | None = None,
        gitlab_credential: tuple[str, str] | None = None,
    ) -> None:
        self._sysconfig = system_config_values or {}
        # M3: per-user GitLab OAuth-app creds (client_id, client_secret)
        # served via GetForgeCredential; None → no credential row.
        self._gitlab_credential = gitlab_credential

    async def create_o_auth_state(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def consume_o_auth_state(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def upsert_user_o_auth_token(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def get_user_o_auth_token(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def delete_user_o_auth_token(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def upsert_forge_installation(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def list_forge_installations(
        self,
        list_forge_installations_request: ListForgeInstallationsRequest,
    ) -> ListForgeInstallationsResponse:
        return ListForgeInstallationsResponse(installations=[])

    async def delete_forge_installation(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected")

    async def get_system_config(
        self,
        get_system_config_request: GetSystemConfigRequest,
    ) -> GetSystemConfigResponse:
        value = self._sysconfig.get(get_system_config_request.key)
        if value is None:
            return GetSystemConfigResponse(found=False)
        return GetSystemConfigResponse(
            value=value,
            found=True,
            entry=SystemConfigEntry(key=get_system_config_request.key),
        )

    async def get_forge_credential(
        self,
        get_forge_credential_request: GetForgeCredentialRequest,
    ) -> GetForgeCredentialResponse:
        req = get_forge_credential_request
        if req.provider != "gitlab" or self._gitlab_credential is None:
            return GetForgeCredentialResponse(found=False)
        client_id, client_secret = self._gitlab_credential
        return GetForgeCredentialResponse(
            found=True,
            entry=ForgeCredentialEntry(
                user_id=req.user_id,
                provider="gitlab",
                client_id=client_id,
                has_secret=bool(client_secret),
                base_url="https://gitlab.example",
            ),
            client_secret=client_secret,
        )


def _full_settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        token_encryption_keys=[Fernet.generate_key().decode("ascii")],
        github_app_id="42",
        github_app_private_key_pem=_TEST_GITHUB_PEM,
        github_api_base_url="https://api.github.example",
    )


# --------------------------------------------------------------------------- #
# build_forge_deps                                                            #
# --------------------------------------------------------------------------- #


# T1.11.b.d: bootstrap no longer reads provider creds from Settings.
# The OAuthFlowProvider reads them from state-service on every flow
# request.  M3: GitLab ``client_id`` / ``client_secret`` are per-user
# (served via GetForgeCredential — see ``_GITLAB_CRED`` below); only the
# deployment-global ``forge.gitlab.base_url`` and the GitHub App (its ID and
# private key — GitHub names the slug itself) stay in system_config.
_FULL_SYSCONFIG = {
    "forge.gitlab.base_url": "https://gitlab.example",
    "forge.github.app_id": "42",
    "forge.github.app_private_key_pem": _TEST_GITHUB_PEM,
}

# Per-user GitLab OAuth-app credential the stub serves for any user_id.
_GITLAB_CRED = ("gl-client", "gl-secret")


@pytest.mark.asyncio
class TestBuildForgeDeps:
    async def test_full_config_wires_everything(self) -> None:
        deps = await build_forge_deps(
            _full_settings(),
            state_client=_FakeStateStub(
                system_config_values=_FULL_SYSCONFIG,
                gitlab_credential=_GITLAB_CRED,
            ),
        )
        try:
            assert isinstance(deps, ForgeServiceDeps)
            # Provider builds flows lazily; base_url (system_config) + the
            # user's per-user creds (GetForgeCredential) → gitlab flow;
            # the App's ID + key (system_config) → github flow.
            gitlab_flow = await deps.flow_provider.get_code_flow("gitlab", "u-1")
            github_flow = await deps.flow_provider.get_github_flow()
            assert isinstance(gitlab_flow, AuthorizationCodeFlow)
            assert isinstance(github_flow, GitHubAppInstallFlow)
            # T1.6: the state-service stub doubles as the connections
            # reader for ListUserForges — structural Protocol conformance.
            assert deps.servicer._connections_reader is not None  # noqa: SLF001
        finally:
            await deps.close()

    async def test_empty_token_encryption_keys_raises(self) -> None:
        s = _full_settings()
        s.token_encryption_keys = []
        with pytest.raises(RuntimeError, match="TOKEN_ENCRYPTION_KEYS"):
            await build_forge_deps(s, state_client=_FakeStateStub())

    async def test_gitlab_only_config_leaves_github_none(self) -> None:
        cfg = {
            k: v for k, v in _FULL_SYSCONFIG.items() if k.startswith("forge.gitlab.")
        }
        deps = await build_forge_deps(
            _full_settings(),
            state_client=_FakeStateStub(
                system_config_values=cfg, gitlab_credential=_GITLAB_CRED,
            ),
        )
        try:
            assert isinstance(
                await deps.flow_provider.get_code_flow("gitlab", "u-1"), AuthorizationCodeFlow,
            )
            assert await deps.flow_provider.get_github_flow() is None
        finally:
            await deps.close()

    async def test_github_only_config_leaves_gitlab_none(self) -> None:
        cfg = {
            k: v for k, v in _FULL_SYSCONFIG.items() if k.startswith("forge.github.")
        }
        deps = await build_forge_deps(
            _full_settings(),
            state_client=_FakeStateStub(system_config_values=cfg),
        )
        try:
            # No base_url + no credential row → gitlab unconfigured.
            assert await deps.flow_provider.get_code_flow("gitlab", "u-1") is None
            assert isinstance(
                await deps.flow_provider.get_github_flow(), GitHubAppInstallFlow,
            )
        finally:
            await deps.close()

    async def test_a_github_app_saved_after_the_page_loaded_is_seen_at_once(
        self,
    ) -> None:
        """Measured 2026-09-28 on Settings → Git Forges.

        The page loads and asks whether GitHub is configured — no, and the reader caches
        that "no" for a minute. The admin saves the App ID and key, and the install button
        stays "not configured" until a reload: every read in that minute is answered from
        the entry the page load left. The flow provider's reads are the ones a person waits
        on (status, install, callback, test), so they go to state-service.
        """
        stub = _FakeStateStub()
        deps = await build_forge_deps(_full_settings(), state_client=stub)
        try:
            assert await deps.flow_provider.get_github_flow() is None
            stub._sysconfig.update({  # noqa: SLF001 - the admin's save, as state-service holds it
                k: v for k, v in _FULL_SYSCONFIG.items() if k.startswith("forge.github.")
            })
            assert isinstance(
                await deps.flow_provider.get_github_flow(), GitHubAppInstallFlow,
            )
        finally:
            await deps.close()

    async def test_no_forges_configured_both_flows_none(self) -> None:
        deps = await build_forge_deps(
            _full_settings(),
            state_client=_FakeStateStub(),  # empty system_config, no creds
        )
        try:
            assert await deps.flow_provider.get_code_flow("gitlab", "u-1") is None
            assert await deps.flow_provider.get_github_flow() is None
        finally:
            await deps.close()


# --------------------------------------------------------------------------- #
# repos_fetcher closure                                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestReposFetcher:
    async def test_fetches_and_json_encodes_repos(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The closure composed inside build_forge_deps:
        (a) asks factory for an InstallationTokenProvider,
        (b) builds a fresh GitHub httpx client via build_github_client,
        (c) calls GitHubAdapter.list_repos,
        (d) serialises the result to JSON,
        (e) closes the per-call http client.

        We exercise (a)-(d) by patching ``build_github_client`` with a
        constructor that returns a MockTransport-backed client.  (e) is
        verified via the ``is_closed`` flag on the returned client ref.
        """
        created_clients: list[httpx.AsyncClient] = []

        def handler(request: httpx.Request) -> httpx.Response:
            # First (and only) call: /installation/repositories
            assert request.url.path == "/installation/repositories"
            return httpx.Response(
                200,
                json={
                    "total_count": 1,
                    "repositories": [
                        {
                            "id": 7,
                            "full_name": "acme/alpha",
                            "clone_url": "https://github.example/acme/alpha.git",
                            "default_branch": "main",
                            "private": True,
                            "description": "alpha repo",
                        },
                    ],
                },
            )

        # Patch build_github_client at the import site inside bootstrap.
        import forge_service.bootstrap as bootstrap_module  # noqa: PLC0415

        def fake_build_github_client(
            base_url: str,
            token_provider: Any,  # noqa: ARG001
            *,
            timeout: float = 30.0,  # noqa: ARG001
            transport: Any = None,  # noqa: ARG001
        ) -> httpx.AsyncClient:
            c = httpx.AsyncClient(
                base_url=base_url,
                transport=httpx.MockTransport(handler),
            )
            created_clients.append(c)
            return c

        monkeypatch.setattr(
            bootstrap_module, "build_github_client", fake_build_github_client,
        )

        # T1.11.b.b: factory reads GitHub creds from system_config; the
        # repos_fetcher closure invokes the factory, so the stub must
        # serve the matching keys — the same pair that makes
        # ``flow_provider.get_github_flow()`` return a real flow.
        s = _full_settings()
        deps = await build_forge_deps(
            s,
            state_client=_FakeStateStub(
                system_config_values={
                    "forge.github.app_id": s.github_app_id,
                    "forge.github.app_private_key_pem": s.github_app_private_key_pem,
                },
            ),
        )
        try:
            # T1.11.b.d: get the flow lazily from the provider rather
            # than reaching into the servicer's private state.
            github_flow = await deps.flow_provider.get_github_flow()
            assert isinstance(github_flow, GitHubAppInstallFlow)
            repos_fetcher = github_flow._fetch_repos  # noqa: SLF001
            repos_json = await repos_fetcher("install-99")
            decoded = json.loads(repos_json)
            assert isinstance(decoded, list)
            assert len(decoded) == 1
            assert decoded[0]["full_name"] == "acme/alpha"
            assert decoded[0]["default_branch"] == "main"
            assert decoded[0]["private"] is True
            # The per-call http client was aclosed after use.
            assert len(created_clients) == 1
            assert created_clients[0].is_closed
        finally:
            await deps.close()


# --------------------------------------------------------------------------- #
# Close lifecycle                                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestCloseLifecycle:
    async def test_close_idempotent(self) -> None:
        deps = await build_forge_deps(
            _full_settings(), state_client=_FakeStateStub(),
        )
        await deps.close()
        await deps.close()  # must not raise
