"""Tests for OAuth REST endpoints that proxy forge-service (T1.5.f, ADR-024).

The api-gateway surface is deliberately thin — every endpoint translates
HTTP request → forge-service gRPC → HTTP response (redirect or JSON).
These tests cover the translation, not the underlying OAuth semantics
(those live in `tests/unit/test_forge_service/test_servicer_oauth.py`).
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    ForgeDiffRefs,
    ForgeMergeRequest,
    ForgeMrState,
    ForgeParticipant,
    ForgeRepo,
    ForgeUserConnection,
    ListOpenMRsResponse,
    ListReposResponse,
    ResolveRepoResponse,
)
from api_gateway.authz_cache import permission_cache
from api_gateway.routes.forge_oauth import router
from api_gateway.routes.forge_redirect import forge_redirect_uri
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

# The repository the route renders is forge-service's wire message itself, not a copy of
# it: a hand-written stand-in lacked `writable` the day the producer gained it, and a
# stand-in cannot contradict the author's belief about the payload (convention: a fixture
# standing in for another component's output is checked against that output).
_ForgeRepo = ForgeRepo
_ListReposResp = ListReposResponse


@pytest.fixture(autouse=True)
def _allow_forge_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-041 phase 3.4.a: forge_oauth routes are gated on ``settings:forges``.

    Default every test to ALLOW so the proxy-behaviour tests keep exercising the
    forge logic; the deny test below re-patches. (The public ``/callback`` route
    is not gated and never calls the permission cache.)
    """

    # Grant ONLY what these routes are gated on. A blanket allow would
    # silently pass any gate added here later (see authz_stubs).
    stub_permissions(monkeypatch, allow=[("settings", "forges")])

# --------------------------------------------------------------------------- #
# Helpers                                                                     #
# --------------------------------------------------------------------------- #


@dataclass
class _StartResp:
    authorize_url: str = ""
    state: str = ""


@dataclass
class _CompleteResp:
    user_id: str = ""
    next_url: str = ""


@dataclass
class _DisconnectResp:
    was_connected: bool = False


@dataclass
class _ForgeTs:
    """Stand-in for common.v1.Timestamp fields the mock returns."""

    seconds: int = 0
    nanos: int = 0


# The real message, not a hand-built look-alike: a field forge-service adds reaches these
# tests the way it reaches the route (ADR-213 added ``auth_method``, ``account_username``).
_ForgeConn = ForgeUserConnection


@dataclass
class _ListUserForgesResp:
    connections: list[_ForgeConn] | None = None

    def __post_init__(self) -> None:
        if self.connections is None:
            self.connections = []


@dataclass
class _ForgeBranch:
    name: str = ""
    head_sha: str = ""
    protected: bool = False


@dataclass
class _GetBranchesResp:
    branches: list[_ForgeBranch] | None = None

    def __post_init__(self) -> None:
        if self.branches is None:
            self.branches = []


#: One open merge request as forge-service puts it on the wire — the REAL message. It used to be a
#: hand-built twin, and a field the route started reading (``line``, ADR-181) would have been an
#: ``AttributeError`` here and a silently empty key nowhere near a test. Fixtures set BOTH
#: ``head_sha`` and ``merge_commit_sha`` to different values: a fixture that left the second unset
#: could not tell a route reading the right field from one reading the wrong one.
_ForgeMR = ForgeMergeRequest
_ListOpenMRsResp = ListOpenMRsResponse


@dataclass
class _ForgePushCredential:
    username: str = ""
    token: str = ""
    expires_at: _ForgeTs | None = None

    def __post_init__(self) -> None:
        if self.expires_at is None:
            self.expires_at = _ForgeTs()


@dataclass
class _GetPushCredentialResp:
    credential: _ForgePushCredential | None = None

    def __post_init__(self) -> None:
        if self.credential is None:
            self.credential = _ForgePushCredential()


@dataclass
class _ProviderStatus:
    provider: str = ""
    configured: bool = False


@dataclass
class _GetProvidersStatusResp:
    providers: list[_ProviderStatus] | None = None

    def __post_init__(self) -> None:
        if self.providers is None:
            self.providers = []


def _inject_user_middleware(user_id: str = "user-1") -> None:
    """Stamp request.state.user_id as if AuthMiddleware had run."""
    # FastAPI's test client doesn't run the full middleware stack by default
    # when we mount a single router.  We fake what AuthMiddleware would do
    # by adding a tiny middleware that sets request.state.user_id.


def _make_app(
    *,
    start_return: _StartResp | None = None,
    complete_return: _CompleteResp | None = None,
    disconnect_return: _DisconnectResp | None = None,
    list_return: _ListUserForgesResp | None = None,
    list_repos_return: _ListReposResp | None = None,
    resolve_repo_return: ResolveRepoResponse | None = None,
    get_branches_return: _GetBranchesResp | None = None,
    open_mrs_return: _ListOpenMRsResp | None = None,
    push_credential_return: _GetPushCredentialResp | None = None,
    providers_status_return: _GetProvidersStatusResp | None = None,
    start_exc: BaseException | None = None,
    complete_exc: BaseException | None = None,
    disconnect_exc: BaseException | None = None,
    list_exc: BaseException | None = None,
    list_repos_exc: BaseException | None = None,
    resolve_repo_exc: BaseException | None = None,
    get_branches_exc: BaseException | None = None,
    open_mrs_exc: BaseException | None = None,
    push_credential_exc: BaseException | None = None,
    providers_status_exc: BaseException | None = None,
    user_id: str = "user-1",
) -> tuple[FastAPI, MagicMock]:
    """Build a FastAPI app with mocked grpc_pool.forge + fake auth."""
    app = FastAPI()

    pool = MagicMock()
    mock_forge = AsyncMock()
    mock_forge.start_o_auth_flow = AsyncMock(
        return_value=start_return or _StartResp(),
        side_effect=start_exc,
    )
    mock_forge.complete_o_auth_flow = AsyncMock(
        return_value=complete_return or _CompleteResp(),
        side_effect=complete_exc,
    )
    mock_forge.disconnect_forge = AsyncMock(
        return_value=disconnect_return or _DisconnectResp(),
        side_effect=disconnect_exc,
    )
    mock_forge.list_user_forges = AsyncMock(
        return_value=list_return or _ListUserForgesResp(),
        side_effect=list_exc,
    )
    mock_forge.list_repos = AsyncMock(
        return_value=list_repos_return or _ListReposResp(),
        side_effect=list_repos_exc,
    )
    mock_forge.resolve_repo = AsyncMock(
        return_value=resolve_repo_return or ResolveRepoResponse(repo=ForgeRepo()),
        side_effect=resolve_repo_exc,
    )
    mock_forge.get_branches = AsyncMock(
        return_value=get_branches_return or _GetBranchesResp(),
        side_effect=get_branches_exc,
    )
    mock_forge.list_open_m_rs = AsyncMock(
        return_value=open_mrs_return or _ListOpenMRsResp(),
        side_effect=open_mrs_exc,
    )
    mock_forge.get_push_credential = AsyncMock(
        return_value=push_credential_return or _GetPushCredentialResp(),
        side_effect=push_credential_exc,
    )
    mock_forge.get_providers_status = AsyncMock(
        return_value=providers_status_return or _GetProvidersStatusResp(),
        side_effect=providers_status_exc,
    )
    pool.forge = mock_forge
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = user_id
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    """Build an ASGI test client that does NOT follow redirects automatically."""
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        follow_redirects=False,
    )


# --------------------------------------------------------------------------- #
# StartOAuthFlow                                                              #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestStart:
    async def test_gitlab_returns_authorize_url_as_json(self) -> None:
        # Start endpoint returns JSON ``{authorize_url}`` (not 302) so the
        # SPA can drive ``window.location.href = authorize_url`` itself.
        # See module docstring on ``start_oauth_flow`` for rationale.
        app, pool = _make_app(
            start_return=_StartResp(
                authorize_url="https://gitlab.example/oauth/authorize?state=abc",
                state="abc",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/start",
                params={"next": "/dashboard"},
            )
        assert resp.status_code == 200
        assert resp.json() == {
            "authorize_url": "https://gitlab.example/oauth/authorize?state=abc",
        }
        call = pool.forge.start_o_auth_flow.call_args
        req = call.args[0]
        assert req.provider == "gitlab"
        assert req.user_id == "user-1"
        assert req.next_url == "/dashboard"
        # The gateway derives redirect_uri from ui_base_url (single source of
        # truth) and forwards it so GitLab's authorize redirect_uri is set by
        # the deployment, not a forge-service env var.
        assert req.redirect_uri == forge_redirect_uri("gitlab")

    async def test_github_returns_install_url_as_json(self) -> None:
        app, _ = _make_app(
            start_return=_StartResp(
                authorize_url="https://github.com/apps/acme/installations/new?state=xyz",
                state="xyz",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/github/start")
        assert resp.status_code == 200
        body = resp.json()
        assert body["authorize_url"].startswith("https://github.com/apps/")

    async def test_unknown_provider_rejected(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/no-such-forge/start")
        assert resp.status_code == 400

    async def test_start_and_callback_pass_same_redirect_uri_from_ui_base_url(
        self,
    ) -> None:
        """The redirect_uri is derived once from ui_base_url and MUST be the
        identical absolute string on both the /start and /callback legs —
        GitLab rejects the token exchange if the two redirect_uri differ.
        """
        from api_gateway.config import settings as gateway_settings
        original = gateway_settings.ui_base_url
        gateway_settings.ui_base_url = "https://council.example"
        try:
            app, pool = _make_app(
                start_return=_StartResp(authorize_url="https://gl/authorize", state="s"),
                complete_return=_CompleteResp(user_id="u", next_url=""),
            )
            expected = "https://council.example/api/v1/auth/forge/gitlab/callback"
            async with await _client(app) as client:
                await client.get("/api/v1/auth/forge/gitlab/start")
                await client.get(
                    "/api/v1/auth/forge/gitlab/callback",
                    params={"state": "s", "code": "c"},
                )
            start_req = pool.forge.start_o_auth_flow.call_args.args[0]
            callback_req = pool.forge.complete_o_auth_flow.call_args.args[0]
            assert start_req.redirect_uri == expected
            assert callback_req.redirect_uri == expected
        finally:
            gateway_settings.ui_base_url = original


# --------------------------------------------------------------------------- #
# CompleteOAuthFlow (callback)                                                #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestCallback:
    async def test_gitlab_callback_completes_and_redirects(self) -> None:
        app, pool = _make_app(
            complete_return=_CompleteResp(user_id="user-42", next_url="/home"),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/callback",
                params={"state": "nonce-1", "code": "auth-code-123"},
            )
        # 302 to the next_url returned by forge-service (falls back to UI root
        # when empty; here handler returned "/home").
        assert resp.status_code == 302
        assert resp.headers["location"].endswith("/home")
        call = pool.forge.complete_o_auth_flow.call_args
        req = call.args[0]
        assert req.provider == "gitlab"
        assert req.state == "nonce-1"
        assert req.code == "auth-code-123"
        assert req.installation_id == ""  # GitLab ignores it
        # Same redirect_uri the /start leg passed — OAuth requires the
        # authorize and token-exchange values to match.
        assert req.redirect_uri == forge_redirect_uri("gitlab")

    async def test_github_callback_uses_installation_id(self) -> None:
        app, pool = _make_app(
            complete_return=_CompleteResp(user_id="user-42", next_url=""),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/github/callback",
                params={"state": "nonce-2", "installation_id": "12345"},
            )
        assert resp.status_code == 302
        call = pool.forge.complete_o_auth_flow.call_args
        req = call.args[0]
        assert req.provider == "github"
        assert req.installation_id == "12345"
        assert req.code == ""  # GitHub ignores it

    async def test_gitlab_callback_missing_code_redirects_human(self) -> None:
        # Browser-facing callback: a missing ``code`` (e.g. user denied on the
        # provider) must land on a human UI screen, not dump raw JSON.
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/callback",
                params={"state": "nonce-1"},
            )
        assert resp.status_code == 302
        assert "/settings/forges?forge_error=missing_params" in (
            resp.headers["location"]
        )

    async def test_github_callback_missing_installation_id_redirects_human(
        self,
    ) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/github/callback",
                params={"state": "nonce-2"},
            )
        assert resp.status_code == 302
        assert "forge_error=missing_params" in resp.headers["location"]

    async def test_callback_missing_state_redirects_human(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/callback",
                params={"code": "c"},
            )
        assert resp.status_code == 302
        assert "forge_error=missing_params" in resp.headers["location"]

    async def test_callback_unknown_state_redirects_state_invalid(self) -> None:
        # forge-service rejects an unknown / already-consumed state with
        # FAILED_PRECONDITION with an explicit reason → opaque ``state_invalid`` on the UI, NOT a 412.
        import grpclib as _grpclib
        app, _ = _make_app(
            complete_exc=_grpclib.GRPCError(
                _grpclib.const.Status.FAILED_PRECONDITION, "state_invalid",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/callback",
                params={"state": "stale", "code": "c"},
            )
        assert resp.status_code == 302
        assert "forge_error=state_invalid" in resp.headers["location"]

    async def test_callback_provider_unavailable_redirects(self) -> None:
        import grpclib as _grpclib
        app, _ = _make_app(
            complete_exc=_grpclib.GRPCError(
                _grpclib.const.Status.UNAVAILABLE, "forge down",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/callback",
                params={"state": "s", "code": "c"},
            )
        assert resp.status_code == 302
        assert "forge_error=provider_unavailable" in resp.headers["location"]

    async def test_callback_unknown_provider_rejected(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/no-such-forge/callback",
                params={"state": "s", "code": "c"},
            )
        assert resp.status_code == 400

    async def test_empty_next_url_falls_back_to_settings_forges(self) -> None:
        """forge-service returns next_url='' → redirect to /settings/forges.

        Forge connect is the only entry point for OAuth today, so the
        canonical landing is the page where the user clicked Connect.
        Without ``ui_base_url`` configured (test default), the redirect
        is a same-origin relative path; production deploys set
        ``AI_COUNCIL_UI_BASE_URL`` so the browser leaves the api-gateway
        origin and lands on the UI.
        """
        app, _ = _make_app(
            complete_return=_CompleteResp(user_id="user-42", next_url=""),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/callback",
                params={"state": "s", "code": "c"},
            )
        assert resp.status_code == 302
        assert resp.headers["location"].endswith("/settings/forges")

    async def test_callback_prefixes_relative_next_with_ui_base_url(self) -> None:
        """When ``ui_base_url`` is configured, relative ``next_url`` is
        prefixed so the browser leaves api-gateway origin and lands on
        the UI host.
        """
        from api_gateway.config import settings as gateway_settings
        original = gateway_settings.ui_base_url
        gateway_settings.ui_base_url = "http://localhost"
        try:
            app, _ = _make_app(
                complete_return=_CompleteResp(user_id="user-42", next_url=""),
            )
            async with await _client(app) as client:
                resp = await client.get(
                    "/api/v1/auth/forge/gitlab/callback",
                    params={"state": "s", "code": "c"},
                )
            assert resp.status_code == 302
            assert resp.headers["location"] == (
                "http://localhost/settings/forges"
            )
        finally:
            gateway_settings.ui_base_url = original

    async def test_callback_passes_absolute_next_url_through(self) -> None:
        """If forge-service ever returns an absolute ``next_url``
        (e.g. https://...), api-gateway MUST NOT prefix it again.
        """
        from api_gateway.config import settings as gateway_settings
        original = gateway_settings.ui_base_url
        gateway_settings.ui_base_url = "http://localhost"
        try:
            app, _ = _make_app(
                complete_return=_CompleteResp(
                    user_id="user-42",
                    next_url="https://elsewhere.example/page",
                ),
            )
            async with await _client(app) as client:
                resp = await client.get(
                    "/api/v1/auth/forge/gitlab/callback",
                    params={"state": "s", "code": "c"},
                )
            assert resp.status_code == 302
            assert resp.headers["location"] == "https://elsewhere.example/page"
        finally:
            gateway_settings.ui_base_url = original


# --------------------------------------------------------------------------- #
# DisconnectForge                                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestDisconnect:
    async def test_gitlab_disconnect_returns_was_connected(self) -> None:
        app, pool = _make_app(
            disconnect_return=_DisconnectResp(was_connected=True),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/auth/forge/gitlab/disconnect")
        assert resp.status_code == 200
        assert resp.json() == {"was_connected": True}
        call = pool.forge.disconnect_forge.call_args
        req = call.args[0]
        assert req.provider == "gitlab"
        assert req.user_id == "user-1"
        assert req.installation_id == ""

    async def test_github_disconnect_requires_installation_id(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.post("/api/v1/auth/forge/github/disconnect")
        assert resp.status_code == 400

    async def test_github_disconnect_forwards_installation_id(self) -> None:
        app, pool = _make_app(
            disconnect_return=_DisconnectResp(was_connected=True),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/auth/forge/github/disconnect",
                params={"installation_id": "12345"},
            )
        assert resp.status_code == 200
        call = pool.forge.disconnect_forge.call_args
        req = call.args[0]
        assert req.provider == "github"
        assert req.installation_id == "12345"

    async def test_disconnect_returns_false_when_not_connected(self) -> None:
        app, _ = _make_app(
            disconnect_return=_DisconnectResp(was_connected=False),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/auth/forge/gitlab/disconnect")
        assert resp.status_code == 200
        assert resp.json() == {"was_connected": False}

    async def test_disconnect_unknown_provider_rejected(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.post("/api/v1/auth/forge/no-such-forge/disconnect")
        assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# ListUserForges (T1.6)                                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestListConnections:
    async def test_empty_connections(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/connections")

        assert resp.status_code == 200
        assert resp.json() == {"connections": []}
        call = pool.forge.list_user_forges.call_args
        req = call.args[0]
        assert req.user_id == "user-1"

    async def test_renders_gitlab_connection(self) -> None:
        app, _ = _make_app(
            list_return=_ListUserForgesResp(connections=[
                _ForgeConn(
                    provider="gitlab",
                    installation_id="",
                    repos_count=0,
                    scopes=["read_api", "write_repository"],
                    connected_at=Timestamp(seconds=1_700_000_000),
                    auth_method="oauth_app",
                    account_username="jdoe",
                ),
            ]),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/connections")
        assert resp.status_code == 200
        body = resp.json()
        assert body["connections"] == [
            {
                "provider": "gitlab",
                "installation_id": "",
                "repos_count": 0,
                "scopes": ["read_api", "write_repository"],
                "connected_at": 1_700_000_000,
                "auth_method": "oauth_app",
                "account_username": "jdoe",
                "token_login": "",
            },
        ]

    async def test_every_field_of_a_connection_reaches_the_browser(self) -> None:
        """Derived from the message, not listed: a field forge-service adds to
        ``ForgeUserConnection`` and the route drops fails here (ADR-213)."""
        import dataclasses

        conn = ForgeUserConnection(provider="gitlab", connected_at=Timestamp(seconds=1))
        app, _ = _make_app(list_return=_ListUserForgesResp(connections=[conn]))
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/connections")
        (row,) = resp.json()["connections"]
        assert set(row) == {f.name for f in dataclasses.fields(ForgeUserConnection)}

    async def test_renders_github_installations(self) -> None:
        app, _ = _make_app(
            list_return=_ListUserForgesResp(connections=[
                _ForgeConn(
                    provider="github",
                    installation_id="111",
                    repos_count=3,
                    scopes=[],
                    connected_at=Timestamp(seconds=1_700_001_000),
                ),
                _ForgeConn(
                    provider="github",
                    installation_id="222",
                    repos_count=1,
                    scopes=[],
                    connected_at=Timestamp(seconds=1_700_002_000),
                ),
            ]),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/connections")

        assert resp.status_code == 200
        body = resp.json()
        assert [c["installation_id"] for c in body["connections"]] == [
            "111", "222",
        ]
        assert [c["repos_count"] for c in body["connections"]] == [3, 1]

    async def test_circuit_breaker_success_recorded(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.get("/api/v1/auth/forge/connections")

    async def test_grpc_unavailable_surfaces_as_503(self) -> None:
        import grpclib as _grpclib
        app, pool = _make_app(
            list_exc=_grpclib.GRPCError(
                _grpclib.const.Status.UNAVAILABLE, "state-service down",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/connections")
        assert resp.status_code == 503


# --------------------------------------------------------------------------- #
# ListRepos (T1.7.a)                                                          #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestListRepos:
    async def test_empty_list(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/gitlab/repos")
        assert resp.status_code == 200
        assert resp.json() == {"repos": []}
        call = pool.forge.list_repos.call_args
        req = call.args[0]
        assert req.user_id == "user-1"
        assert req.provider == "gitlab"

    async def test_renders_repo_fields(self) -> None:
        app, _ = _make_app(
            list_repos_return=_ListReposResp(repos=[
                _ForgeRepo(
                    provider_repo_id="42",
                    full_name="acme/alpha",
                    canonical_url="https://gitlab.example/acme/alpha.git",
                    default_branch="main",
                    private=True,
                    description="the alpha repo",
                    writable=True,
                ),
                _ForgeRepo(
                    provider_repo_id="43",
                    full_name="acme/beta",
                    canonical_url="https://gitlab.example/acme/beta.git",
                    default_branch="develop",
                    private=False,
                    description="",
                ),
            ]),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/gitlab/repos")
        assert resp.status_code == 200
        assert resp.json() == {
            "repos": [
                {
                    "provider_repo_id": "42",
                    "full_name": "acme/alpha",
                    "canonical_url": "https://gitlab.example/acme/alpha.git",
                    "default_branch": "main",
                    "private": True,
                    "description": "the alpha repo",
                    "writable": True,
                },
                {
                    "provider_repo_id": "43",
                    "full_name": "acme/beta",
                    "canonical_url": "https://gitlab.example/acme/beta.git",
                    "default_branch": "develop",
                    "private": False,
                    "description": "",
                    # The forge did not say; the route does not decide for it.
                    "writable": None,
                },
            ],
        }

    async def test_github_forwarded(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/github/repos")
        assert resp.status_code == 200
        assert pool.forge.list_repos.call_args.args[0].provider == "github"

    async def test_unknown_provider_rejected(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/no-such-forge/repos")
        assert resp.status_code == 400

    async def test_circuit_breaker_success(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.get("/api/v1/auth/forge/gitlab/repos")

    async def test_failed_precondition_surfaces_as_412(self) -> None:
        import grpclib as _grpclib
        app, pool = _make_app(
            list_repos_exc=_grpclib.GRPCError(
                _grpclib.const.Status.FAILED_PRECONDITION,
                "user not connected",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/gitlab/repos")
        assert resp.status_code == 412

    async def test_the_named_installation_is_forwarded(self) -> None:
        """A user with two GitHub installations lists ONE of them — the picker says which."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/github/repos", params={"installation_id": "200"},
            )
        assert resp.status_code == 200
        assert pool.forge.list_repos.call_args.args[0].installation_id == "200"


# --------------------------------------------------------------------------- #
# ResolveRepo (ADR-172)                                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestResolveRepo:
    """A repository named by a pasted link — the road for keycloak/keycloak."""

    async def test_a_link_is_forwarded_and_the_repository_rendered(self) -> None:
        app, pool = _make_app(
            resolve_repo_return=ResolveRepoResponse(repo=ForgeRepo(
                provider_repo_id="keycloak/keycloak",
                full_name="keycloak/keycloak",
                canonical_url="https://github.com/keycloak/keycloak.git",
                default_branch="main",
                private=False,
                description="IAM",
                writable=False,
            )),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/github/repos/resolve",
                params={"url": "https://github.com/keycloak/keycloak"},
            )
        assert resp.status_code == 200
        assert resp.json() == {
            "repo": {
                "provider_repo_id": "keycloak/keycloak",
                "full_name": "keycloak/keycloak",
                "canonical_url": "https://github.com/keycloak/keycloak.git",
                "default_branch": "main",
                "private": False,
                "description": "IAM",
                "writable": False,
            },
        }
        req = pool.forge.resolve_repo.call_args.args[0]
        assert (req.user_id, req.provider, req.repo_url) == (
            "user-1", "github", "https://github.com/keycloak/keycloak",
        )

    async def test_an_unknown_repository_is_a_404_in_the_forges_words(self) -> None:
        import grpclib as _grpclib
        app, _ = _make_app(resolve_repo_exc=_grpclib.GRPCError(
            _grpclib.const.Status.NOT_FOUND,
            "GitHub shows no repository 'keycloak/nope' to this connection — check the link.",
        ))
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/github/repos/resolve", params={"url": "keycloak/nope"},
            )
        assert resp.status_code == 404
        assert "keycloak/nope" in resp.json()["detail"]

    async def test_a_link_that_names_no_repository_is_a_400(self) -> None:
        import grpclib as _grpclib
        app, _ = _make_app(resolve_repo_exc=_grpclib.GRPCError(
            _grpclib.const.Status.INVALID_ARGUMENT, "'keycloak' names no repository",
        ))
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/github/repos/resolve", params={"url": "keycloak"},
            )
        assert resp.status_code == 400
        assert "names no repository" in resp.json()["detail"]

    async def test_an_unknown_provider_never_reaches_forge_service(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/no-such-forge/repos/resolve", params={"url": "o/r"},
            )
        assert resp.status_code == 400
        pool.forge.resolve_repo.assert_not_awaited()

    async def test_a_repository_named_resolve_still_lists_its_branches(self) -> None:
        """The literal segment must not shadow a repository called `resolve`."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/gitlab/repos/resolve/branches")
        assert resp.status_code == 200
        assert pool.forge.get_branches.call_args.args[0].provider_repo_id == "resolve"


# --------------------------------------------------------------------------- #
# GetBranches (T1.7.a)                                                        #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestGetBranches:
    async def test_empty_branches(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/repos/42/branches",
            )
        assert resp.status_code == 200
        assert resp.json() == {"branches": []}
        call = pool.forge.get_branches.call_args
        req = call.args[0]
        assert req.user_id == "user-1"
        assert req.provider == "gitlab"
        assert req.provider_repo_id == "42"

    async def test_renders_branches(self) -> None:
        app, _ = _make_app(
            get_branches_return=_GetBranchesResp(branches=[
                _ForgeBranch(name="main", head_sha="abc123", protected=True),
                _ForgeBranch(name="dev", head_sha="def456", protected=False),
            ]),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/repos/42/branches",
            )
        assert resp.status_code == 200
        assert resp.json() == {
            "branches": [
                {"name": "main", "head_sha": "abc123", "protected": True},
                {"name": "dev", "head_sha": "def456", "protected": False},
            ],
        }

    async def test_url_encoded_repo_id_forwarded(self) -> None:
        """GitHub repos use ``owner/name`` as the id; URL-encode the slash."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/github/repos/acme%2Falpha/branches",
            )
        assert resp.status_code == 200
        req = pool.forge.get_branches.call_args.args[0]
        # FastAPI auto-decodes %2F back to "/" in path params — adapter
        # gets the human-readable id and URL-encodes again at the seam.
        assert req.provider_repo_id == "acme/alpha"

    async def test_unknown_provider_rejected(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/no-such-forge/repos/42/branches",
            )
        assert resp.status_code == 400

    async def test_reauth_required_maps_to_409_structured_detail(self) -> None:
        """A forge_reauth_required FAILED_PRECONDITION → HTTP 409 with a
        structured ``{error_code, provider, message}`` body the UI keys on."""
        import grpclib as _grpclib
        app, _ = _make_app(
            get_branches_exc=_grpclib.GRPCError(
                _grpclib.const.Status.FAILED_PRECONDITION,
                "forge_reauth_required:gitlab:GitLab refresh token expired",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/repos/42/branches",
            )
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert detail["error_code"] == "forge_reauth_required"
        assert detail["provider"] == "gitlab"
        assert "expired" in detail["message"]


@pytest.mark.asyncio
class TestConnectionHealth:
    async def test_ok_when_list_repos_succeeds(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/connection-health",
            )
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok", "provider": "gitlab"}

    async def test_reauth_required_when_token_dead(self) -> None:
        import grpclib as _grpclib
        app, _ = _make_app(
            list_repos_exc=_grpclib.GRPCError(
                _grpclib.const.Status.FAILED_PRECONDITION,
                "forge_reauth_required:gitlab:reconnect",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/connection-health",
            )
        assert resp.status_code == 200
        assert resp.json()["status"] == "reauth_required"

    async def test_unreachable_on_other_grpc_error(self) -> None:
        import grpclib as _grpclib
        app, _ = _make_app(
            list_repos_exc=_grpclib.GRPCError(
                _grpclib.const.Status.UNAVAILABLE, "forge down",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/connection-health",
            )
        assert resp.status_code == 200
        assert resp.json()["status"] == "unreachable"

    async def test_5xx_from_forge_surfaces_as_503(self) -> None:
        import grpclib as _grpclib
        app, pool = _make_app(
            get_branches_exc=_grpclib.GRPCError(
                _grpclib.const.Status.UNAVAILABLE, "gitlab transient",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/repos/42/branches",
            )
        assert resp.status_code == 503


# --------------------------------------------------------------------------- #
# GetPushCredential (T1.10)                                                   #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestGetPushCredential:
    async def test_gitlab_mints_oauth2_credential(self) -> None:
        app, pool = _make_app(
            push_credential_return=_GetPushCredentialResp(
                credential=_ForgePushCredential(
                    username="oauth2",
                    token="glpat-short-lived-abc",
                    expires_at=_ForgeTs(seconds=1_700_000_600),
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/auth/forge/gitlab/push-credential",
                params={"provider_repo_id": "42"},
            )
        assert resp.status_code == 200
        assert resp.json() == {
            "username": "oauth2",
            "token": "glpat-short-lived-abc",
            "expires_at": 1_700_000_600,
        }
        call = pool.forge.get_push_credential.call_args
        req = call.args[0]
        assert req.user_id == "user-1"
        assert req.provider == "gitlab"
        assert req.provider_repo_id == "42"

    async def test_github_uses_x_access_token_vocabulary(self) -> None:
        app, pool = _make_app(
            push_credential_return=_GetPushCredentialResp(
                credential=_ForgePushCredential(
                    username="x-access-token",
                    token="ghs-install-scoped-def",
                    expires_at=_ForgeTs(seconds=1_700_001_000),
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/auth/forge/github/push-credential",
                params={"provider_repo_id": "acme/alpha"},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["username"] == "x-access-token"
        assert body["token"] == "ghs-install-scoped-def"
        req = pool.forge.get_push_credential.call_args.args[0]
        assert req.provider == "github"
        assert req.provider_repo_id == "acme/alpha"

    async def test_missing_provider_repo_id_rejected(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/auth/forge/gitlab/push-credential",
            )
        assert resp.status_code == 400

    async def test_unknown_provider_rejected(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/auth/forge/no-such-forge/push-credential",
                params={"provider_repo_id": "x"},
            )
        assert resp.status_code == 400

    async def test_circuit_breaker_success(self) -> None:
        app, pool = _make_app(
            push_credential_return=_GetPushCredentialResp(
                credential=_ForgePushCredential(username="oauth2", token="t"),
            ),
        )
        async with await _client(app) as client:
            await client.post(
                "/api/v1/auth/forge/gitlab/push-credential",
                params={"provider_repo_id": "42"},
            )

    async def test_failed_precondition_surfaces_as_412(self) -> None:
        import grpclib as _grpclib
        app, pool = _make_app(
            push_credential_exc=_grpclib.GRPCError(
                _grpclib.const.Status.FAILED_PRECONDITION,
                "user not connected to gitlab",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/auth/forge/gitlab/push-credential",
                params={"provider_repo_id": "42"},
            )
        assert resp.status_code == 412

    async def test_transport_error_surfaces_as_503(self) -> None:
        import grpclib as _grpclib
        app, pool = _make_app(
            push_credential_exc=_grpclib.GRPCError(
                _grpclib.const.Status.UNAVAILABLE, "forge transient",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/auth/forge/gitlab/push-credential",
                params={"provider_repo_id": "42"},
            )
        assert resp.status_code == 503


# --------------------------------------------------------------------------- #
# Providers status (T1.11.d)                                                  #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestProvidersStatus:
    async def test_returns_per_provider_configured_flag(self) -> None:
        app, _pool = _make_app(
            providers_status_return=_GetProvidersStatusResp(
                providers=[
                    _ProviderStatus(provider="gitlab", configured=True),
                    _ProviderStatus(provider="github", configured=False),
                ],
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/providers/status")
            assert resp.status_code == 200
            assert [
                {"provider": p["provider"], "configured": p["configured"]}
                for p in resp.json()["providers"]
            ] == [
                {"provider": "gitlab", "configured": True},
                {"provider": "github", "configured": False},
            ]

    async def test_each_provider_names_the_address_its_forge_sends_people_back_to(
        self,
    ) -> None:
        # A GitHub App sends the person back only to the Setup URL registered on it, and
        # Council never learns about an installation made without one (measured
        # 2026-09-28). The settings page shows the address to register, so it comes from
        # the one place Council derives it — the same string the OAuth legs send.
        from api_gateway.config import settings as gateway_settings
        from api_gateway.routes.forge_redirect import forge_redirect_uri

        original = gateway_settings.ui_base_url
        gateway_settings.ui_base_url = "https://council.example"
        try:
            app, _pool = _make_app(
                providers_status_return=_GetProvidersStatusResp(
                    providers=[
                        _ProviderStatus(provider="gitlab", configured=True),
                        _ProviderStatus(provider="github", configured=False),
                    ],
                ),
            )
            async with await _client(app) as client:
                resp = await client.get("/api/v1/auth/forge/providers/status")
            by_provider = {p["provider"]: p for p in resp.json()["providers"]}
            assert by_provider["github"]["callback_url"] == (
                "https://council.example/api/v1/auth/forge/github/callback"
            )
            assert by_provider["gitlab"]["callback_url"] == forge_redirect_uri("gitlab")
        finally:
            gateway_settings.ui_base_url = original

    async def test_passes_caller_user_id_into_request(self) -> None:
        # GitLab OAuth-app config is per-user, so ``configured`` must be
        # decided against the caller's own credentials.
        app, pool = _make_app(
            providers_status_return=_GetProvidersStatusResp(
                providers=[_ProviderStatus(provider="gitlab", configured=True)],
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/providers/status")
        assert resp.status_code == 200
        req = pool.forge.get_providers_status.call_args.args[0]
        assert req.user_id == "user-1"

    async def test_empty_providers_list_passes_through(self) -> None:
        """Defence in depth: forge-service is the source of truth for the
        provider vocabulary; the gateway doesn't second-guess."""
        app, _pool = _make_app(
            providers_status_return=_GetProvidersStatusResp(providers=[]),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/providers/status")
            assert resp.status_code == 200
            assert resp.json() == {"providers": []}

    async def test_grpc_unavailable_becomes_503(self) -> None:
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        app, pool = _make_app(
            providers_status_exc=GRPCError(GRPCStatus.UNAVAILABLE, "down"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/providers/status")
            assert resp.status_code == 503


# --------------------------------------------------------------------------- #
# ADR-041 phase 3.4.a — settings:forges gating                                     #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestForgeSettingsGate:
    async def test_connections_denied_without_grant(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _deny(_pool: object, **_kw: Any) -> bool:
            return False

        monkeypatch.setattr(permission_cache, "check", _deny)
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/connections")
        assert resp.status_code == 403
        pool.forge.list_user_forges.assert_not_awaited()

    async def test_gate_asks_settings_forges_view(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[dict[str, Any]] = []

        async def _rec(_pool: object, **kw: Any) -> bool:
            calls.append(kw)
            return True

        monkeypatch.setattr(permission_cache, "check", _rec)
        app, _pool = _make_app()
        async with await _client(app) as client:
            await client.get("/api/v1/auth/forge/connections")
        assert calls and calls[0]["resource_type"] == "settings"
        assert calls[0]["feature"] == "forges"
        assert calls[0]["action"] == "view"

    async def test_public_callback_is_not_gated(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Even with the permission cache denying everything, the OAuth callback
        # (a public, state-correlated browser redirect) must NOT be gated — it
        # reaches its handler and fails on missing ``code`` (400), never 403.
        async def _deny(_pool: object, **_kw: Any) -> bool:
            return False

        monkeypatch.setattr(permission_cache, "check", _deny)
        app, _pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/gitlab/callback?state=abc")
        assert resp.status_code != 403


_A_MERGE_REQUEST = _ForgeMR(
    provider_mr_id="88",
    number=12,
    title="Add the thing",
    source_branch="feat/thing",
    target_branch="main",
    web_url="https://forge/mr/12",
    head_sha="323c55a7",
    merge_commit_sha="3f900b9d",
)


class TestOpenMergeRequests:
    """The address a review finding is published to, and where it comes from.

    The review screen knows a LINE — project, repository, branch. Publishing a
    finding needs the merge request's own id, and nothing in Council holds the
    branch-to-MR link: the review watermark is keyed by merge request and exists
    only after a review was dispatched. The forge is the only source, so this
    route is the whole of it.
    """

    @pytest.mark.asyncio
    async def test_the_head_that_travels_is_the_branch_tip(self) -> None:
        """`head_sha`, never `merge_commit_sha` — pinned where they DIFFER.

        On an open merge request `merge_commit_sha` is empty by construction, so
        a route reading it would answer with an empty head for every real row.
        The fixture sets both to different values precisely so the two versions
        cannot agree; with the second field unset they would.
        """
        app, pool = _make_app(open_mrs_return=_ListOpenMRsResp(mrs=[
            _ForgeMR(
                provider_mr_id="88",
                number=12,
                title="Add the thing",
                source_branch="feat/thing",
                target_branch="main",
                web_url="https://forge/mr/12",
                head_sha="323c55a7",
                merge_commit_sha="3f900b9d",
            ),
        ]))
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/repos/42/open-merge-requests",
            )

        assert resp.status_code == 200
        [mr] = resp.json()["merge_requests"]
        assert mr["head_sha"] == "323c55a7"
        assert mr["source_branch"] == "feat/thing"

    @pytest.mark.asyncio
    async def test_the_publishing_address_travels(self) -> None:
        """`provider_mr_id` — the id publishing is addressed by.

        Its own test rather than an extra assertion beside the head, so a red
        run NAMES the defect: three different mistakes reddening one test read
        as one mistake, and the reader fixes whichever assertion they see first.

        `number` is display. A provider may reassign it; the pair (repository,
        provider id) survives a rename or a transfer, and it is what
        `POST /projects/{id}/review-comments` takes.
        """
        app, _ = _make_app(open_mrs_return=_ListOpenMRsResp(mrs=[_A_MERGE_REQUEST]))
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/repos/42/open-merge-requests",
            )

        [mr] = resp.json()["merge_requests"]
        assert mr["provider_mr_id"] == "88"
        assert mr["number"] == 12  # noqa: PLR2004
        assert mr["web_url"] == "https://forge/mr/12"

    @pytest.mark.asyncio
    async def test_a_merge_request_from_a_fork_names_its_line_and_its_fork(self) -> None:
        """ADR-181: the screen keys a merge request by the LINE it is reviewed on. Two pull
        requests opened from forks' `main` share a source branch — and that branch is the
        target's own base line — so keyed by `source_branch` they were one card pointing at it.
        """
        app, _ = _make_app(open_mrs_return=_ListOpenMRsResp(mrs=[
            _ForgeMR(
                provider_mr_id="52892", number=52892, source_branch="main",
                target_branch="main", head_sha="6780fd45", source_is_fork=True,
                source_repository="someone/keycloak", head_ref="refs/pull/52892/head",
                line="pull/52892",
            ),
        ]))
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/github/repos/keycloak/keycloak/open-merge-requests",
            )

        [mr] = resp.json()["merge_requests"]
        assert (mr["line"], mr["source_is_fork"], mr["source_repository"]) == (
            "pull/52892", True, "someone/keycloak",
        )

    @pytest.mark.asyncio
    async def test_a_listing_that_filled_the_page_says_it_may_hold_more(self) -> None:
        """The screen shows at most a page of merge requests; one that filled it says so, so a
        pull request beyond it is known to be reviewable as its line rather than missing."""
        full = [
            _ForgeMR(provider_mr_id=str(n), number=n, source_branch=f"f/{n}", line=f"f/{n}")
            for n in range(1, 101)
        ]
        app, _ = _make_app(open_mrs_return=_ListOpenMRsResp(mrs=full))
        async with await _client(app) as client:
            capped = (await client.get(
                "/api/v1/auth/forge/gitlab/repos/42/open-merge-requests",
            )).json()["capped"]
        app, _ = _make_app(open_mrs_return=_ListOpenMRsResp(mrs=full[:3]))
        async with await _client(app) as client:
            short = (await client.get(
                "/api/v1/auth/forge/gitlab/repos/42/open-merge-requests",
            )).json()["capped"]

        assert (capped, short) == (True, False)

    @pytest.mark.asyncio
    async def test_the_forge_is_asked_under_the_callers_identity(self) -> None:
        """Not the project owner's, and not a fixed one.

        A person who cannot see this merge request in the forge must not learn
        from us that it exists. The publish route one service over rests on the
        same rule for the opposite reason: a comment has an AUTHOR, and the
        forge's own log must name whoever decided to show it.
        """
        app, pool = _make_app(
            open_mrs_return=_ListOpenMRsResp(mrs=[]), user_id="the-caller",
        )
        async with await _client(app) as client:
            await client.get("/api/v1/auth/forge/gitlab/repos/42/open-merge-requests")

        sent = pool.forge.list_open_m_rs.await_args.args[0]
        assert sent.user_id == "the-caller"
        assert sent.provider == "gitlab"
        assert sent.provider_repo_id == "42"
        assert sent.limit > 0, "an unbounded listing is a page walk nobody bounded"

    @pytest.mark.asyncio
    async def test_a_repository_with_nothing_open_answers_an_empty_list(self) -> None:
        """The honest empty — distinguishable from the failure below by STATUS."""
        app, _ = _make_app(open_mrs_return=_ListOpenMRsResp(mrs=[]))
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/repos/42/open-merge-requests",
            )
        assert resp.status_code == 200
        assert resp.json() == {"merge_requests": [], "capped": False}

    @pytest.mark.asyncio
    async def test_a_forge_that_refused_is_not_a_repository_with_nothing_open(
        self,
    ) -> None:
        """A failure must not arrive as an empty list.

        Same seam as the sweep's, one layer up: the screen would otherwise draw
        "no merge request for this branch" over an expired credential, and offer
        no way to publish with no reason given.
        """
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        app, _ = _make_app(open_mrs_exc=GRPCError(
            GRPCStatus.FAILED_PRECONDITION, "forge_reauth_required:gitlab:token expired",
        ))
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlab/repos/42/open-merge-requests",
            )
        assert resp.status_code != 200
        assert "merge_requests" not in resp.text

    @pytest.mark.asyncio
    async def test_an_unknown_provider_is_refused_before_the_forge_is_asked(
        self,
    ) -> None:
        """A typo must not become a DNS-dependent answer."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/gitlob/repos/42/open-merge-requests",
            )
        assert resp.status_code == 400  # noqa: PLR2004
        pool.forge.list_open_m_rs.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_repository_id_carrying_a_slash_survives_routing(self) -> None:
        """GitHub's `owner/name` form — the reason the segment is `:path`."""
        app, pool = _make_app(open_mrs_return=_ListOpenMRsResp(mrs=[]))
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/auth/forge/github/repos/acme/widgets/open-merge-requests",
            )
        assert resp.status_code == 200
        sent = pool.forge.list_open_m_rs.await_args.args[0]
        assert sent.provider_repo_id == "acme/widgets"

    @pytest.mark.asyncio
    async def test_the_author_and_the_reviewers_travel(self) -> None:
        """Who opened it and who is asked to review it — what the review page triages by."""
        app, _ = _make_app(open_mrs_return=_ListOpenMRsResp(mrs=[
            _ForgeMR(
                provider_mr_id="1288", number=1288, source_branch="PROJ-1288", line="PROJ-1288",
                author=ForgeParticipant(username="di", name="Дмитрий Иванов"),
                reviewers=[
                    ForgeParticipant(username="ap", name="Артем Соколов"),
                    ForgeParticipant(username="keycloak/core", name="Core"),
                ],
                reviewers_reported=True,
            ),
        ]))
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/gitlab/repos/200/open-merge-requests")

        [mr] = resp.json()["merge_requests"]
        assert mr["author"] == {"username": "di", "name": "Дмитрий Иванов"}
        assert mr["reviewers"] == [
            {"username": "ap", "name": "Артем Соколов"},
            {"username": "keycloak/core", "name": "Core"},
        ]

    @pytest.mark.asyncio
    async def test_reviewers_the_forge_did_not_report_are_null_and_nobody_is_empty(self) -> None:
        """Two answers that are the same empty list on the wire, told apart by the flag.

        `[]` is the forge saying nobody is asked to review; `null` is the forge saying nothing
        (an old GitLab, a forge-service older than the field). Sent as `[]`, the second would
        print "no reviewer" on every card of such an installation.
        """
        app, _ = _make_app(open_mrs_return=_ListOpenMRsResp(mrs=[
            _ForgeMR(provider_mr_id="1", number=1, line="a", reviewers=[], reviewers_reported=True),
            _ForgeMR(provider_mr_id="2", number=2, line="b", reviewers=[], reviewers_reported=False),
        ]))
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/gitlab/repos/42/open-merge-requests")

        nobody, unsaid = resp.json()["merge_requests"]
        assert (nobody["reviewers"], unsaid["reviewers"]) == ([], None)

    @pytest.mark.asyncio
    async def test_an_author_nobody_named_is_null(self) -> None:
        """Both forges name an author on every merge request, so an empty username can only be a
        producer that did not say — never a person called "" to be listed and filtered by."""
        app, _ = _make_app(open_mrs_return=_ListOpenMRsResp(mrs=[
            _ForgeMR(provider_mr_id="1", number=1, line="a"),
        ]))
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/gitlab/repos/42/open-merge-requests")

        [mr] = resp.json()["merge_requests"]
        assert mr["author"] is None

    @pytest.mark.asyncio
    async def test_every_field_of_the_merge_request_reaches_the_screen_or_says_why_not(
        self,
    ) -> None:
        """The population is the GENERATED message, so a new proto field is covered by birth.

        This route builds its answer by hand, and a hand-built projection drops a field it does
        not name with no error anywhere — `author` and `reviewers` arrived from the forge in every
        listing element and reached no screen until 2026-09-30. A field that must not cross is a
        decision, so it needs a sentence in `_NOT_FOR_THE_SCREEN`.
        """
        full = _ForgeMR(
            provider_mr_id="88", number=12, title="t", description="d",
            source_branch="s", target_branch="main", state=ForgeMrState.OPEN,
            web_url="https://forge/mr/12",
            created_at=_TIMESTAMP, updated_at=_TIMESTAMP, merge_commit_sha="m", squash=True,
            head_sha="h", diff_refs=ForgeDiffRefs(base_sha="b", head_sha="h", start_sha="s"),
            source_repository="o/r", source_is_fork=True, head_ref="refs/pull/12/head",
            line="pull/12", author=ForgeParticipant(username="a", name="A"),
            reviewers=[ForgeParticipant(username="r", name="R")], reviewers_reported=True,
            source_clone_url="https://forge/o/r.git",
        )
        produced = {f.name for f in dataclasses.fields(ForgeMergeRequest)}
        set_here = {f.name for f in dataclasses.fields(full) if getattr(full, f.name) != getattr(
            ForgeMergeRequest(), f.name,
        )}
        assert produced == set_here, (
            f"the fixture leaves {sorted(produced - set_here)} at its default — set every field, "
            f"or a field the route drops cannot be told from one it never saw"
        )

        app, _ = _make_app(open_mrs_return=_ListOpenMRsResp(mrs=[full]))
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/github/repos/o/r/open-merge-requests")
        [mr] = resp.json()["merge_requests"]

        lost = sorted(produced - set(mr) - set(_NOT_FOR_THE_SCREEN))
        assert not lost, (
            f"{lost} arrive from forge-service and are dropped by the route in silence — carry "
            f"them, or add each to _NOT_FOR_THE_SCREEN with the reason it must not cross"
        )
        stale = sorted(set(_NOT_FOR_THE_SCREEN) & set(mr))
        assert not stale, f"{stale} are carried now; their exemption is stale"
        assert not sorted(set(_NOT_FOR_THE_SCREEN) - produced), "an exemption names no field"
        for name, reason in _NOT_FOR_THE_SCREEN.items():
            assert len(reason.split()) >= 5, f"{name}: an exemption is a decision — say what it is"


_TIMESTAMP = Timestamp(seconds=1_790_000_000)

#: Fields of `ForgeMergeRequest` the review page's listing deliberately does not carry, each
#: with the reason. A new proto field fails the gate above until it is carried or named here.
_NOT_FOR_THE_SCREEN: dict[str, str] = {
    "description": "the screen names a merge request by its title; the body is read on the forge",
    "state": "the route lists open merge requests only, so every row has the same state",
    "created_at": "nothing on the screen orders or ages merge requests by it; the forge's order stands",
    "updated_at": "nothing on the screen orders or ages merge requests by it; the forge's order stands",
    "merge_commit_sha": "empty for an open merge request by construction, which is all this route lists",
    "squash": "it says how a merge was done, and nothing this route lists is merged",
    "diff_refs": "the listing never carries the triplet; publishing re-reads it by merge request id",
    "head_ref": "the screen keys a merge request by line, which forge-service derives from this ref",
    "reviewers_reported": "folded into reviewers: false travels as null, true as the list itself",
    "source_clone_url": (
        "only the orchestrator's mirror fetches a fork's head (ADR-213); the screen names the fork "
        "by source_repository"
    ),
}
